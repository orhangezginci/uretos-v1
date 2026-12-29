"""
Database access for user-query-service (READ ONLY).

Customer users are read from the tenant DB, super_admin accounts (reserved tenant id 'system')
from system_db, which also resolves tenant_id -> connection info. A stale cached tenant engine
is rebuilt once.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Callable, TypeVar

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from models import SystemSessionModel, SystemUserModel, TenantSessionModel, TenantUserModel

log = logging.getLogger("user-query-service.db")

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)
SYSTEM_TENANT = "system"  # reserved in contracts/cloudevent-v1.0.json

_system_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True, hide_parameters=True)
_tenant_engines: dict[str, Engine] = {}

T = TypeVar("T")

_PUBLIC_FIELDS = ("user_id", "email", "name", "role", "status", "must_change_password")


class TenantNotFound(RuntimeError):
    pass


def _get_engine(tenant_id: str) -> Engine:
    if tenant_id == SYSTEM_TENANT:
        return _system_engine
    engine = _tenant_engines.get(tenant_id)
    if engine is not None:
        return engine

    with _system_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT postgres_host, postgres_port, postgres_user, "
                "postgres_password, postgres_db FROM tenants WHERE tenant_id = :t"
            ),
            {"t": tenant_id},
        ).fetchone()

    if row is None:
        raise TenantNotFound(f"Tenant '{tenant_id}' not found in registry.")

    url = URL.create(
        "postgresql+psycopg",
        username=row.postgres_user,
        password=row.postgres_password,
        host=row.postgres_host,
        port=row.postgres_port,
        database=row.postgres_db,
    )
    engine = _tenant_engines[tenant_id] = create_engine(url, pool_pre_ping=True, hide_parameters=True)
    return engine


def _run(tenant_id: str, operation: Callable[[Engine], T]) -> T:
    try:
        return operation(_get_engine(tenant_id))
    except OperationalError:
        log.warning("Database access failed for '%s' - reconnecting and retrying once", tenant_id)
        engine = _tenant_engines.pop(tenant_id, None)
        if engine is not None:
            engine.dispose()
        return operation(_get_engine(tenant_id))


def _select(engine: Engine, tenant_id: str, fields: tuple, email: str | None = None) -> list[dict]:
    model = SystemUserModel if tenant_id == SYSTEM_TENANT else TenantUserModel
    if not inspect(engine).has_table(model.__tablename__):
        return []  # nobody has been created yet
    statement = select(model).where(model.archived_at.is_(None)).order_by(model.name, model.user_id)
    if email is not None:
        statement = statement.where(model.email == email)
    with Session(engine) as db:
        return [{field: getattr(user, field) for field in fields} for user in db.scalars(statement)]


def read_users(tenant_id: str) -> list[dict]:
    """Everyone not deleted, sorted by name, without password hashes."""
    return _run(tenant_id, lambda engine: _select(engine, tenant_id, _PUBLIC_FIELDS))


def read_credentials(tenant_id: str, email: str) -> dict | None:
    """The user with this e-mail INCLUDING the password hash, or None. Only for the login check."""
    fields = _PUBLIC_FIELDS + ("password_hash",)
    users = _run(tenant_id, lambda engine: _select(engine, tenant_id, fields, email.strip().lower()))
    return users[0] if users else None


def _select_session(engine: Engine, tenant_id: str, secret_hash: str) -> dict | None:
    system = tenant_id == SYSTEM_TENANT
    session, user = (SystemSessionModel, SystemUserModel) if system else (TenantSessionModel, TenantUserModel)
    if not inspect(engine).has_table(session.__tablename__):
        return None
    statement = select(session, user).join(user, user.user_id == session.user_id).where(
        session.secret_hash == secret_hash, session.expires_at > datetime.now(timezone.utc),
        user.status == "active", user.archived_at.is_(None))
    with Session(engine) as db:
        row = db.execute(statement).first()
        return row and {
            "session_id": row[0].session_id,
            "workplace_id": row[0].workplace_id,
            "expires_at": row[0].expires_at.isoformat(),
            "user": {field: getattr(row[1], field) for field in _PUBLIC_FIELDS},
        }


def read_session(tenant_id: str, secret_hash: str) -> dict | None:
    """The running session with its user as they are NOW, or None if either is no longer valid."""
    return _run(tenant_id, lambda engine: _select_session(engine, tenant_id, secret_hash))
