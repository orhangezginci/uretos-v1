"""
Database access for licence-command-service: only system_db, the tenant DBs are not involved.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import create_engine, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from licence_rules import LicenceRejected, check_fields
from models import ActivationLogModel, Base, LicenceModel, WorkplaceModel

log = logging.getLogger("licence-command-service.db")

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)
IP_RETENTION_DAYS = int(os.environ.get("ACTIVATION_IP_RETENTION_DAYS", "90"))

# hide_parameters: a database error must not write hashes or IP addresses to the log.
_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True, hide_parameters=True)


def init_db() -> None:
    Base.metadata.create_all(bind=_engine)


def _get_licence(db: Session, tenant_id: str) -> LicenceModel:
    """Locks the licence: two PCs activated at the same moment must not share the last free place."""
    licence = db.scalar(select(LicenceModel).where(LicenceModel.tenant_id == tenant_id).with_for_update())
    if licence is None:
        raise LicenceRejected("licence_not_found", f"Tenant '{tenant_id}' has no licence.")
    return licence


def _used_workplaces(db: Session, tenant_id: str) -> int:
    return db.scalar(select(func.count()).select_from(WorkplaceModel).where(
        WorkplaceModel.tenant_id == tenant_id, WorkplaceModel.released_at.is_(None)))


def _check_key_is_free(db: Session, key_hash: str) -> None:
    """Asked first, because PostgreSQL writes the value to its log when the unique rule rejects it."""
    if db.scalar(select(LicenceModel.tenant_id).where(LicenceModel.key_hash == key_hash)) is not None:
        raise LicenceRejected("key_in_use", "This activation key is already in use.")


def _public(db: Session, licence: LicenceModel) -> dict:
    """What may leave this service: never a hash."""
    db.flush()
    return {
        "tenant_id": licence.tenant_id,
        "status": licence.status,
        "max_workplaces": licence.max_workplaces,
        "used_workplaces": _used_workplaces(db, licence.tenant_id),
    }


def _run(tenant_id: str, action: str, operation: Callable[[Session], dict]):
    """One transaction. -> (result, error_reason, error_code). error_code: invalid_licence, licence_exists,
    licence_not_found, licence_blocked, key_in_use, unknown_key, no_free_workplace, workplaces_in_use,
    workplace_not_found, tenant_not_found, system_db_unreachable, internal_error."""
    try:
        with Session(_engine) as db:
            result = operation(db)
            db.commit()
            return result, None, None

    except LicenceRejected as e:
        return None, e.reason, e.code

    except IntegrityError as e:
        if "key_hash" in str(e.orig):
            return None, "This activation key is already in use.", "key_in_use"
        log.error("%s violated a database rule for '%s': %s", action, tenant_id, type(e.orig).__name__)
        return None, "Internal error.", "internal_error"

    except OperationalError:
        # Full details only in the log: the reason travels to external clients.
        log.exception("System database not reachable")
        return None, "System database not reachable.", "system_db_unreachable"

    except Exception:
        log.exception("%s failed for '%s'", action, tenant_id)
        return None, "Internal error.", "internal_error"


def issue_licence(tenant_id: str, data: dict):
    def operation(db: Session) -> dict:
        fields = check_fields(data, ("key_hash", "max_workplaces"))
        # `tenants` belongs to tenant-command-service: READ ONLY here.
        if db.execute(text("SELECT 1 FROM tenants WHERE tenant_id = :t"), {"t": tenant_id}).first() is None:
            raise LicenceRejected("tenant_not_found", f"Tenant '{tenant_id}' not found in registry.")
        if db.get(LicenceModel, tenant_id) is not None:
            raise LicenceRejected("licence_exists", f"Tenant '{tenant_id}' already has a licence.")
        _check_key_is_free(db, fields["key_hash"])
        licence = LicenceModel(tenant_id=tenant_id, status="active", **fields)
        db.add(licence)
        return _public(db, licence)
    return _run(tenant_id, "Issuing a licence", operation)


def replace_key(tenant_id: str, data: dict):
    """The old key stops working at once, PCs that are already activated keep running."""
    def operation(db: Session) -> dict:
        fields = check_fields(data, ("key_hash",))
        licence = _get_licence(db, tenant_id)
        _check_key_is_free(db, fields["key_hash"])
        licence.key_hash = fields["key_hash"]
        licence.key_issued_at = datetime.now(timezone.utc)
        return _public(db, licence)
    return _run(tenant_id, "Replacing a key", operation)


def update_licence(tenant_id: str, data: dict):
    def operation(db: Session) -> dict:
        changes = check_fields(data, (), ("max_workplaces", "status"))
        if not changes:
            raise LicenceRejected("invalid_licence", "Nothing to update.")
        licence = _get_licence(db, tenant_id)
        used = _used_workplaces(db, tenant_id)
        if changes.get("max_workplaces", used) < used:
            raise LicenceRejected("workplaces_in_use", f"{used} workplaces are in use. Release some of them first.")
        for field, value in changes.items():
            setattr(licence, field, value)
        return _public(db, licence)
    return _run(tenant_id, "Updating a licence", operation)


def release_workplace(tenant_id: str, data: dict):
    def operation(db: Session) -> dict:
        workplace_id = data.get("workplace_id")
        if set(data) != {"workplace_id"} or not isinstance(workplace_id, str):
            raise LicenceRejected("invalid_licence", "Exactly 'workplace_id' is required.")
        licence = _get_licence(db, tenant_id)
        workplace = db.get(WorkplaceModel, workplace_id)
        if workplace is None or workplace.tenant_id != tenant_id or workplace.released_at is not None:
            raise LicenceRejected("workplace_not_found", f"Workplace '{workplace_id}' not found.")
        workplace.released_at = datetime.now(timezone.utc)
        return {**_public(db, licence), "workplace_id": workplace_id}
    return _run(tenant_id, "Releasing a workplace", operation)


def _activate(db: Session, fields: dict, seen: dict) -> dict:
    tenant_id = db.scalar(select(LicenceModel.tenant_id).where(LicenceModel.key_hash == fields["key_hash"]))
    if tenant_id is None:
        raise LicenceRejected("unknown_key", "This activation key is not valid.")
    seen["tenant_id"] = tenant_id
    licence = _get_licence(db, tenant_id)
    if licence.key_hash != fields["key_hash"]:  # replaced while we waited for the lock
        raise LicenceRejected("unknown_key", "This activation key is not valid.")
    if licence.status != "active":
        raise LicenceRejected("licence_blocked", "This licence is blocked.")

    workplace = db.scalar(select(WorkplaceModel).where(WorkplaceModel.secret_hash == fields["secret_hash"]))
    if workplace is None:
        if _used_workplaces(db, tenant_id) >= licence.max_workplaces:
            raise LicenceRejected("no_free_workplace", f"All {licence.max_workplaces} workplaces are in use.")
        workplace = WorkplaceModel(
            workplace_id=f"WP-{uuid.uuid4().hex[:12].upper()}", tenant_id=tenant_id,
            name=fields["name"], secret_hash=fields["secret_hash"],
        )
        db.add(workplace)
    elif workplace.tenant_id != tenant_id or workplace.released_at is not None:
        raise LicenceRejected("invalid_licence", "This PC needs a new secret to be activated again.")
    # else: the same request again, for example after a lost answer. It must not use a second place.
    seen["workplace_id"] = workplace.workplace_id
    return {**_public(db, licence), "workplace_id": workplace.workplace_id, "name": workplace.name}


def activate_workplace(_tenant_id: str, data: dict):
    """The caller does not know the customer yet, the key tells it."""
    seen = {"tenant_id": None, "workplace_id": None}

    def operation(db: Session) -> dict:
        fields = check_fields(data, ("key_hash", "secret_hash", "name"), ("ip_address", "user_agent"))
        seen.update({field: fields.get(field) for field in ("ip_address", "user_agent")})
        return _activate(db, fields, seen)

    result, reason, code = _run("system", "Activating a workplace", operation)
    if code:
        seen["workplace_id"] = None
    _log_activation(code or "activated", seen)
    return result, reason, code


def _log_activation(result: str, seen: dict) -> None:
    """In its own transaction, so that failed attempts are kept as well."""
    try:
        with Session(_engine) as db:
            db.add(ActivationLogModel(result=result, **seen))
            limit = datetime.now(timezone.utc) - timedelta(days=IP_RETENTION_DAYS)
            db.execute(
                update(ActivationLogModel)
                .where(ActivationLogModel.created_at < limit,
                       or_(ActivationLogModel.ip_address.is_not(None), ActivationLogModel.user_agent.is_not(None)))
                .values(ip_address=None, user_agent=None)
            )
            db.commit()
    except Exception:
        # A missing log entry must not undo an activation that has already happened.
        log.exception("Activation attempt could not be recorded")
