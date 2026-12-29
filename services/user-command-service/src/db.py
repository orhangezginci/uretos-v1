"""
Database access for user-command-service.

- tenant DB (one per tenant): the `users` of this tenant, roles admin and user.
- system_db: `system_users`, role super_admin, addressed with the reserved tenant id 'system'.
  It also resolves tenant_id -> connection info via `tenants` (READ ONLY usage here).

Tenant engines are created on first use and cached. After a re-provisioning they hold stale
credentials: run_in_scope() drops them on an OperationalError and retries exactly once.
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Callable, TypeVar

from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from models import (SYSTEM_ROLES, TENANT_ROLES, Base, SystemSessionModel, SystemUserModel, TenantSessionModel,
                    TenantUserModel)
from user_rules import (UserRejected, validate_first_admin, validate_new_user, validate_password, validate_secret_hash,
                        validate_session, validate_update)

log = logging.getLogger("user-command-service.db")

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)
SYSTEM_TENANT = "system"  # reserved in contracts/cloudevent-v1.0.json

# A freshly provisioned tenant-postgres container may not accept connections yet.
SCHEMA_RETRY_ATTEMPTS = int(os.environ.get("TENANT_DB_RETRY_ATTEMPTS", "6"))
SCHEMA_RETRY_DELAY_SECONDS = float(os.environ.get("TENANT_DB_RETRY_DELAY_SECONDS", "2"))

# hide_parameters: a database error must not write e-mails or password hashes to the log.
_system_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True, hide_parameters=True)
_tenant_engines: dict[str, Engine] = {}

T = TypeVar("T")

_PUBLIC_FIELDS = ("user_id", "email", "name", "role", "status", "must_change_password")


class TenantNotFound(RuntimeError):
    pass


def init_db() -> None:
    """Creates the tables of the super_admins. Tenant tables are created on first use."""
    Base.metadata.create_all(bind=_system_engine, tables=[SystemUserModel.__table__, SystemSessionModel.__table__])


def _ensure_tenant_schema(engine: Engine, tenant_id: str) -> None:
    for attempt in range(1, SCHEMA_RETRY_ATTEMPTS + 1):
        try:
            Base.metadata.create_all(bind=engine, tables=[TenantUserModel.__table__, TenantSessionModel.__table__])
            return
        except OperationalError:
            if attempt == SCHEMA_RETRY_ATTEMPTS:
                raise
            log.warning(
                "Tenant DB of '%s' not ready (attempt %d/%d), retrying...",
                tenant_id, attempt, SCHEMA_RETRY_ATTEMPTS,
            )
            time.sleep(SCHEMA_RETRY_DELAY_SECONDS)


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
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
    try:
        _ensure_tenant_schema(engine, tenant_id)
    except Exception:
        engine.dispose()
        raise

    _tenant_engines[tenant_id] = engine
    log.info("Tenant engine for '%s' ready", tenant_id)
    return engine


def run_in_scope(tenant_id: str, operation: Callable[[Engine], T]) -> T:
    """Runs operation(engine) on the DB holding the users, rebuilding a stale tenant engine once."""
    try:
        return operation(_get_engine(tenant_id))
    except OperationalError:
        log.warning("Database access failed for '%s' - reconnecting and retrying once", tenant_id)
        engine = _tenant_engines.pop(tenant_id, None)
        if engine is not None:
            engine.dispose()
        return operation(_get_engine(tenant_id))


def _model(tenant_id: str):
    return SystemUserModel if tenant_id == SYSTEM_TENANT else TenantUserModel


def _session_model(tenant_id: str):
    return SystemSessionModel if tenant_id == SYSTEM_TENANT else TenantSessionModel


def _roles(tenant_id: str) -> tuple:
    return SYSTEM_ROLES if tenant_id == SYSTEM_TENANT else TENANT_ROLES


def _public(user) -> dict:
    """What may leave this service: never the password hash."""
    return {field: getattr(user, field) for field in _PUBLIC_FIELDS}


def _get_user(db: Session, tenant_id: str, user_id: str, archived_at: datetime | None = None):
    user = db.get(_model(tenant_id), user_id)
    # The same timestamp means a retry follows our own successful commit.
    if user is None or user.archived_at not in (None, archived_at):
        raise UserRejected("user_not_found", f"User '{user_id}' not found.")
    return user


def _is_working_admin(user, admin_role: str) -> bool:
    return user.role == admin_role and user.status == "active" and user.archived_at is None


def _check_admin_left(db: Session, tenant_id: str) -> None:
    """Without an active admin nobody could manage the users any more."""
    model, admin_role = _model(tenant_id), _roles(tenant_id)[0]
    db.flush()
    if db.scalar(select(model.user_id).where(
            model.role == admin_role, model.status == "active", model.archived_at.is_(None)).limit(1)) is None:
        raise UserRejected("last_admin", f"At least one active {admin_role} must remain.")


def _check_email_is_free(db: Session, tenant_id: str, email: str, user_id: str) -> None:
    """Asked first, because PostgreSQL writes the e-mail to its log when the unique rule rejects it."""
    model = _model(tenant_id)
    if db.scalar(select(model.user_id).where(
            model.email == email, model.archived_at.is_(None), model.user_id != user_id)) is not None:
        raise UserRejected("email_taken", "A user with this e-mail already exists.")


def _lock_users(db: Session) -> None:
    """Two admins removing each other at the same moment must not both succeed."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('uretos.users'))"))


def _end_sessions(db: Session, tenant_id: str, user_id: str, keep_session_id: str | None = None) -> None:
    model = _session_model(tenant_id)
    statement = delete(model).where(model.user_id == user_id)
    if keep_session_id is not None:
        statement = statement.where(model.session_id != keep_session_id)
    db.execute(statement)


def _change_user(engine: Engine, tenant_id: str, user_id: str, changes: dict, keep_session_id: str | None = None) -> dict:
    with Session(engine) as db:  # one transaction: lock, change, check
        _lock_users(db)
        user = _get_user(db, tenant_id, user_id, changes.get("archived_at"))
        if "email" in changes:
            _check_email_is_free(db, tenant_id, changes["email"], user_id)
        was_admin = _is_working_admin(user, _roles(tenant_id)[0])
        for field, value in changes.items():
            setattr(user, field, value)
        if was_admin and not _is_working_admin(user, _roles(tenant_id)[0]):
            _check_admin_left(db, tenant_id)  # raising here rolls the change back
        if "password_hash" in changes or user.status != "active" or user.archived_at is not None:
            _end_sessions(db, tenant_id, user_id, keep_session_id)
        db.commit()
        return {"user": _public(user)}


def _insert_user(engine: Engine, tenant_id: str, user_id: str, fields: dict) -> dict:
    model = _model(tenant_id)
    with Session(engine) as db:
        user = db.get(model, user_id)  # already there if a retry follows a successful commit
        if user is None:
            _check_email_is_free(db, tenant_id, fields["email"], user_id)
            owner = {} if tenant_id == SYSTEM_TENANT else {"tenant_id": tenant_id}
            user = model(user_id=user_id, **owner, **fields)
            db.add(user)
            db.commit()
        return {"user": _public(user)}


def _insert_first_admin(engine: Engine, tenant_id: str, user_id: str, fields: dict) -> dict:
    model = _model(tenant_id)
    with Session(engine) as db:  # one transaction: two PCs at once must not both create the first admin
        _lock_users(db)
        user = db.get(model, user_id)  # already there if a retry follows a successful commit
        if user is None:
            if db.scalar(select(model.user_id).limit(1)) is not None:
                raise UserRejected("users_exist", "The first admin has already been created.")
            owner = {} if tenant_id == SYSTEM_TENANT else {"tenant_id": tenant_id}
            user = model(user_id=user_id, role=_roles(tenant_id)[0], **owner, **fields)
            db.add(user)
            db.commit()
        return {"user": _public(user)}


def _insert_session(engine: Engine, tenant_id: str, user_id: str, session_id: str, fields: dict) -> dict:
    model = _session_model(tenant_id)
    with Session(engine) as db:
        _lock_users(db)  # the user must not be blocked between the check and the new session
        session = db.get(model, session_id)  # already there if a retry follows a successful commit
        if session is None:
            if _get_user(db, tenant_id, user_id).status != "active":
                raise UserRejected("user_blocked", "This user is blocked.")
            db.execute(delete(model).where(model.expires_at < datetime.now(timezone.utc)))
            db.add(model(session_id=session_id, user_id=user_id, **fields))
            db.commit()
        return {"session": {"session_id": session_id, "user_id": user_id}}


def _delete_session(engine: Engine, tenant_id: str, secret_hash: str) -> dict:
    model = _session_model(tenant_id)
    with Session(engine) as db:
        session = db.scalar(select(model).where(model.secret_hash == secret_hash))
        if session is None:
            raise UserRejected("session_not_found", "Session not found.")
        ended = {"session_id": session.session_id, "user_id": session.user_id}
        db.delete(session)
        db.commit()
        return {"session": ended}


def _run(tenant_id: str, action: str, operation: Callable[[], dict]) -> tuple[dict | None, str | None, str | None]:
    """-> ({"user": ...} or {"session": ...}, error_reason, error_code). error_code: invalid_user, email_taken,
    user_not_found, user_blocked, users_exist, last_admin, session_not_found, tenant_not_found,
    tenant_db_unreachable, internal_error."""
    try:
        return operation(), None, None

    except UserRejected as e:
        return None, e.reason, e.code

    except TenantNotFound as e:
        return None, str(e), "tenant_not_found"

    except IntegrityError as e:
        if "users_email" in str(e.orig):
            return None, "A user with this e-mail already exists.", "email_taken"
        log.error("%s violated a database rule for '%s': %s", action, tenant_id, type(e.orig).__name__)
        return None, "Internal error.", "internal_error"

    except OperationalError:
        # Full details only in the log: the reason travels to external clients.
        log.exception("Database not reachable for '%s'", tenant_id)
        return None, "Tenant database not reachable.", "tenant_db_unreachable"

    except Exception:
        log.exception("%s failed for '%s'", action, tenant_id)
        return None, "Internal error.", "internal_error"


def create_user(tenant_id: str, data: dict):
    def operation() -> dict:
        fields = validate_new_user(data, _roles(tenant_id))
        user_id = f"US-{uuid.uuid4().hex[:12].upper()}"
        return run_in_scope(tenant_id, lambda engine: _insert_user(engine, tenant_id, user_id, fields))
    return _run(tenant_id, "Creating a user", operation)


def create_first_admin(tenant_id: str, data: dict):
    """Only works while there is no user at all."""
    def operation() -> dict:
        fields = validate_first_admin(data)
        user_id = f"US-{uuid.uuid4().hex[:12].upper()}"
        return run_in_scope(tenant_id, lambda engine: _insert_first_admin(engine, tenant_id, user_id, fields))
    return _run(tenant_id, "Creating the first admin", operation)


def update_user(tenant_id: str, user_id: str, data: dict):
    def operation() -> dict:
        changes = validate_update(data, _roles(tenant_id))
        return run_in_scope(tenant_id, lambda engine: _change_user(engine, tenant_id, user_id, changes))
    return _run(tenant_id, "Updating a user", operation)


def set_password(tenant_id: str, user_id: str, data: dict):
    def operation() -> dict:
        changes, keep = validate_password(data), data.get("keep_session_id")
        return run_in_scope(tenant_id, lambda engine: _change_user(engine, tenant_id, user_id, changes, keep))
    return _run(tenant_id, "Setting a password", operation)


def archive_user(tenant_id: str, user_id: str, data: dict):
    """Soft delete: the row is kept, the e-mail becomes free again."""
    def operation() -> dict:
        if data:
            raise UserRejected("invalid_user", f"Unknown field(s): {', '.join(sorted(data))}")
        changes = {"archived_at": datetime.now(timezone.utc)}
        return run_in_scope(tenant_id, lambda engine: _change_user(engine, tenant_id, user_id, changes))
    return _run(tenant_id, "Deleting a user", operation)


def start_session(tenant_id: str, user_id: str, data: dict):
    """The sender has checked the password."""
    def operation() -> dict:
        fields = validate_session(data)
        session_id = str(uuid.uuid4())
        return run_in_scope(tenant_id, lambda engine: _insert_session(engine, tenant_id, user_id, session_id, fields))
    return _run(tenant_id, "Starting a session", operation)


def end_session(tenant_id: str, data: dict):
    def operation() -> dict:
        if set(data) != {"secret_hash"}:
            raise UserRejected("invalid_user", "Exactly 'secret_hash' is required.")
        secret_hash = validate_secret_hash(data["secret_hash"])
        return run_in_scope(tenant_id, lambda engine: _delete_session(engine, tenant_id, secret_hash))
    return _run(tenant_id, "Ending a session", operation)
