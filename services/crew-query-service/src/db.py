"""
Database access for crew-query-service (READ ONLY).

system-postgres resolves tenant_id -> connection info; `crew_members` lives in the tenant DB
and is created by crew-command-service. A stale cached engine is rebuilt once.
"""
from __future__ import annotations

import logging
import os

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from models import CrewMemberModel

log = logging.getLogger("crew-query-service.db")

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)

_system_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True)
_tenant_engines: dict[str, Engine] = {}

_FIELDS = ("member_id", "name", "role_id", "clearance_level", "skills", "zone", "focus", "progress")


class TenantNotFound(RuntimeError):
    pass


def _get_tenant_engine(tenant_id: str) -> Engine:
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
    engine = _tenant_engines[tenant_id] = create_engine(url, pool_pre_ping=True)
    return engine


def _read_members(engine: Engine) -> list[dict]:
    if not inspect(engine).has_table(CrewMemberModel.__tablename__):
        return []  # nobody has been created for this tenant yet
    statement = (
        select(CrewMemberModel)
        .where(CrewMemberModel.archived_at.is_(None))
        .order_by(CrewMemberModel.name, CrewMemberModel.member_id)
    )
    with Session(engine) as db:
        return [{field: getattr(m, field) for field in _FIELDS} for m in db.scalars(statement)]


def list_members(tenant_id: str) -> list[dict]:
    """All members of a tenant that are not archived, sorted by name."""
    try:
        return _read_members(_get_tenant_engine(tenant_id))
    except OperationalError:
        log.warning("Tenant DB access failed for '%s' - dropping cached engine and retrying once", tenant_id)
        engine = _tenant_engines.pop(tenant_id, None)
        if engine is not None:
            engine.dispose()
        return _read_members(_get_tenant_engine(tenant_id))
