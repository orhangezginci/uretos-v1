"""
Database access for crew-command-service.

Two databases are involved:

- system-postgres (READ ONLY usage here): resolves tenant_id -> connection info via `tenants`.
- tenant-postgres (one instance per tenant): the `crew_members` table lives here.
  Engines are created lazily per tenant and cached.

Engine cache:
  If a tenant is re-provisioned, the cached engine holds stale credentials.
  run_in_tenant() drops it on an OperationalError and retries exactly once.
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Callable, TypeVar

from sqlalchemy import create_engine, delete, inspect, select, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from crew_rules import CrewRejected, validate_new_member, validate_update
from models import Base, CrewAssignmentModel, CrewMemberModel, LovModel, MachineRequirementModel

log = logging.getLogger("crew-command-service.db")

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)

# A freshly provisioned tenant-postgres container may not accept connections yet.
SCHEMA_RETRY_ATTEMPTS = int(os.environ.get("TENANT_DB_RETRY_ATTEMPTS", "6"))
SCHEMA_RETRY_DELAY_SECONDS = float(os.environ.get("TENANT_DB_RETRY_DELAY_SECONDS", "2"))

_system_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True)
_tenant_engines: dict[str, Engine] = {}

T = TypeVar("T")


class TenantNotFound(RuntimeError):
    pass


def init_db() -> None:
    """Only verifies that the system registry is reachable. Tenant tables are created on first use."""
    with _system_engine.connect() as conn:
        conn.execute(text("SELECT 1"))


def role_exists(role_id: int) -> bool:
    """True if role_id is a known crew role (in any language)."""
    statement = select(LovModel.id).where(LovModel.lov_type == "crew_role", LovModel.group_id == role_id).limit(1)
    with _system_engine.connect() as conn:
        return conn.execute(statement).first() is not None


def _ensure_tenant_schema(engine: Engine, tenant_id: str) -> None:
    for attempt in range(1, SCHEMA_RETRY_ATTEMPTS + 1):
        try:
            # Explicit list: `lov` shares this Base but belongs to system_db.
            tables = [m.__table__ for m in (CrewMemberModel, CrewAssignmentModel, MachineRequirementModel)]
            Base.metadata.create_all(bind=engine, tables=tables)
            return
        except OperationalError:
            if attempt == SCHEMA_RETRY_ATTEMPTS:
                raise
            log.warning(
                "Tenant DB of '%s' not ready (attempt %d/%d), retrying...",
                tenant_id, attempt, SCHEMA_RETRY_ATTEMPTS,
            )
            time.sleep(SCHEMA_RETRY_DELAY_SECONDS)


def _invalidate_tenant_engine(tenant_id: str) -> None:
    """Drops the cached engine of a tenant and closes its connection pool."""
    engine = _tenant_engines.pop(tenant_id, None)
    if engine is not None:
        engine.dispose()


def get_tenant_engine(tenant_id: str, force_reconnect: bool = False) -> Engine:
    if force_reconnect:
        _invalidate_tenant_engine(tenant_id)
    else:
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
    engine = create_engine(url, pool_pre_ping=True)
    try:
        _ensure_tenant_schema(engine, tenant_id)
    except Exception:
        engine.dispose()
        raise

    _tenant_engines[tenant_id] = engine
    log.info("Tenant engine for '%s' ready", tenant_id)
    return engine


def run_in_tenant(tenant_id: str, operation: Callable[[Engine], T]) -> T:
    """Runs operation(engine) on the tenant DB, rebuilding a stale engine once."""
    try:
        return operation(get_tenant_engine(tenant_id))
    except OperationalError:
        log.warning("Tenant DB access failed for '%s' - dropping cached engine and retrying once", tenant_id)
        return operation(get_tenant_engine(tenant_id, force_reconnect=True))


def _insert_member(engine: Engine, member_id: str, tenant_id: str, fields: dict) -> dict:
    with Session(engine) as db:
        member = db.get(CrewMemberModel, member_id)  # already there if a retry follows a successful commit
        if member is None:
            member = CrewMemberModel(member_id=member_id, tenant_id=tenant_id, **fields)
            db.add(member)
            db.commit()
        return {"member_id": member.member_id, **{key: getattr(member, key) for key in fields}}


def create_crew_member(tenant_id: str, data: dict) -> tuple[dict | None, str | None, str | None]:
    """-> (member, error_reason, error_code). error_code: invalid_crew_member, tenant_not_found,
    tenant_db_unreachable, internal_error."""
    try:
        fields = validate_new_member(data)
        if not role_exists(fields["role_id"]):
            raise CrewRejected("invalid_crew_member", f"Unknown role_id: {fields['role_id']}")
        member_id = f"CR-{uuid.uuid4().hex[:12].upper()}"
        member = run_in_tenant(tenant_id, lambda engine: _insert_member(engine, member_id, tenant_id, fields))
        return member, None, None

    except CrewRejected as e:
        return None, e.reason, e.code

    except TenantNotFound as e:
        return None, str(e), "tenant_not_found"

    except OperationalError:
        # Full details only in the log: the reason travels to external clients.
        log.exception("Tenant database not reachable for tenant '%s'", tenant_id)
        return None, "Tenant database not reachable.", "tenant_db_unreachable"

    except Exception:
        log.exception("Creating a crew member failed for tenant '%s'", tenant_id)
        return None, "Internal error.", "internal_error"

_MEMBER_FIELDS = ("member_id", "name", "role_id", "clearance_level", "skills", "zone", "focus", "progress")


def _check_assignments(db: Session, member: CrewMemberModel, old_role_id: int, old_level: int, old_zone: str) -> None:
    """Rejects an update that would break a rule on a machine the member is assigned to.
    Only what the update makes worse is checked, so other fields stay editable."""
    new_role = member.role_id != old_role_id
    lower_level = member.clearance_level < old_level
    into_training = member.zone == "training" and old_zone != "training"
    if not (new_role or lower_level or into_training):
        return

    machine_ids = db.scalars(
        select(CrewAssignmentModel.machine_id)
        .where(CrewAssignmentModel.member_id == member.member_id)
        .order_by(CrewAssignmentModel.machine_id)  # fixed lock order, no deadlocks
    ).all()
    for machine_id in machine_ids:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:m))"), {"m": machine_id})
        requirement = db.get(MachineRequirementModel, machine_id)
        min_level = requirement.min_clearance_level if requirement else 1

        if lower_level and member.clearance_level < min_level:
            raise CrewRejected("clearance_too_low", f"Machine '{machine_id}' requires clearance level {min_level}.")
        if into_training and min_level >= TRAINING_BLOCKED_FROM_LEVEL:
            raise CrewRejected("training_not_allowed", f"Members in training cannot work on '{machine_id}'.")
        if new_role and db.execute(
            select(CrewMemberModel.member_id)
            .join(CrewAssignmentModel, CrewAssignmentModel.member_id == CrewMemberModel.member_id)
            .where(CrewAssignmentModel.machine_id == machine_id,
                   CrewMemberModel.role_id == member.role_id,
                   CrewMemberModel.member_id != member.member_id,
                   CrewMemberModel.archived_at.is_(None))
            .limit(1)
        ).first():
            raise CrewRejected("role_taken", f"Machine '{machine_id}' already has a member with this role.")


def _apply_update(engine: Engine, tenant_id: str, member_id: str, changes: dict) -> dict:
    with Session(engine) as db:
        member = db.get(CrewMemberModel, member_id)
        if member is None or member.tenant_id != tenant_id or member.archived_at is not None:
            raise CrewRejected("member_not_found", f"Crew member '{member_id}' not found.")
        before = (member.role_id, member.clearance_level, member.zone)
        for field, value in changes.items():
            setattr(member, field, value)
        _check_assignments(db, member, *before)  # raising here rolls the update back
        db.commit()
        return {field: getattr(member, field) for field in _MEMBER_FIELDS}


def update_crew_member(tenant_id: str, member_id: str, data: dict) -> tuple[dict | None, str | None, str | None]:
    """-> (member, error_reason, error_code). error_code: invalid_crew_member, member_not_found,
    tenant_not_found, tenant_db_unreachable, internal_error."""
    try:
        changes = validate_update(data)
        if "role_id" in changes and not role_exists(changes["role_id"]):
            raise CrewRejected("invalid_crew_member", f"Unknown role_id: {changes['role_id']}")
        member = run_in_tenant(tenant_id, lambda engine: _apply_update(engine, tenant_id, member_id, changes))
        return member, None, None

    except CrewRejected as e:
        return None, e.reason, e.code

    except TenantNotFound as e:
        return None, str(e), "tenant_not_found"

    except OperationalError:
        log.exception("Tenant database not reachable for tenant '%s'", tenant_id)
        return None, "Tenant database not reachable.", "tenant_db_unreachable"

    except Exception:
        log.exception("Updating crew member '%s' failed for tenant '%s'", member_id, tenant_id)
        return None, "Internal error.", "internal_error"


def _apply_archive(engine: Engine, tenant_id: str, member_id: str, archived_at: datetime) -> dict:
    with Session(engine) as db:
        member = db.get(CrewMemberModel, member_id)
        # The same timestamp means a retry follows our own successful commit.
        if member is None or member.tenant_id != tenant_id or member.archived_at not in (None, archived_at):
            raise CrewRejected("member_not_found", f"Crew member '{member_id}' not found.")
        member.archived_at = archived_at
        # An archived member works nowhere: free their role on every machine.
        db.execute(delete(CrewAssignmentModel).where(CrewAssignmentModel.member_id == member_id))
        db.commit()
        return {field: getattr(member, field) for field in _MEMBER_FIELDS}


def archive_crew_member(tenant_id: str, member_id: str) -> tuple[dict | None, str | None, str | None]:
    """Soft delete: the row is kept. -> (member, error_reason, error_code)."""
    try:
        now = datetime.now(timezone.utc)
        member = run_in_tenant(tenant_id, lambda engine: _apply_archive(engine, tenant_id, member_id, now))
        return member, None, None

    except CrewRejected as e:
        return None, e.reason, e.code

    except TenantNotFound as e:
        return None, str(e), "tenant_not_found"

    except OperationalError:
        log.exception("Tenant database not reachable for tenant '%s'", tenant_id)
        return None, "Tenant database not reachable.", "tenant_db_unreachable"

    except Exception:
        log.exception("Archiving crew member '%s' failed for tenant '%s'", member_id, tenant_id)
        return None, "Internal error.", "internal_error"


TRAINING_BLOCKED_FROM_LEVEL = 3  # members in training stay off machines of this level and higher


def _machine_exists(db: Session, tenant_id: str, machine_id: str) -> bool:
    # `machines` belongs to machine-command-service: READ ONLY here.
    return inspect(db.connection()).has_table("machines") and db.execute(
        text("SELECT 1 FROM machines WHERE machine_id = :m AND tenant_id = :t"),
        {"m": machine_id, "t": tenant_id},
    ).first() is not None


def _apply_assignment(engine: Engine, tenant_id: str, member_id: str, machine_id: str) -> dict:
    with Session(engine) as db:  # one transaction: lock, check, write
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:m))"), {"m": machine_id})

        member = db.get(CrewMemberModel, member_id)
        if member is None or member.tenant_id != tenant_id or member.archived_at is not None:
            raise CrewRejected("member_not_found", f"Crew member '{member_id}' not found.")

        if not _machine_exists(db, tenant_id, machine_id):
            raise CrewRejected("machine_not_found", f"Machine '{machine_id}' not found.")

        result = {"member_id": member_id, "machine_id": machine_id}
        if db.get(CrewAssignmentModel, (member_id, machine_id)) is not None:
            return result  # already assigned

        requirement = db.get(MachineRequirementModel, machine_id)
        min_level = requirement.min_clearance_level if requirement else 1
        if member.clearance_level < min_level:
            raise CrewRejected("clearance_too_low", f"Machine '{machine_id}' requires clearance level {min_level}.")
        if member.zone == "training" and min_level >= TRAINING_BLOCKED_FROM_LEVEL:
            raise CrewRejected("training_not_allowed", f"Members in training cannot work on '{machine_id}'.")

        same_role = db.execute(
            select(CrewMemberModel.member_id)
            .join(CrewAssignmentModel, CrewAssignmentModel.member_id == CrewMemberModel.member_id)
            .where(CrewAssignmentModel.machine_id == machine_id,
                   CrewMemberModel.role_id == member.role_id,
                   CrewMemberModel.archived_at.is_(None))
            .limit(1)
        ).first()
        if same_role:
            raise CrewRejected("role_taken", f"Machine '{machine_id}' already has a member with this role.")

        db.add(CrewAssignmentModel(member_id=member_id, machine_id=machine_id, tenant_id=tenant_id))
        db.commit()
        return result


def assign_member(tenant_id: str, member_id: str, machine_id: str) -> tuple[dict | None, str | None, str | None]:
    """-> (assignment, error_reason, error_code). error_code: member_not_found, machine_not_found,
    clearance_too_low, training_not_allowed, role_taken, tenant_not_found, tenant_db_unreachable, internal_error."""
    try:
        assignment = run_in_tenant(tenant_id, lambda engine: _apply_assignment(engine, tenant_id, member_id, machine_id))
        return assignment, None, None

    except CrewRejected as e:
        return None, e.reason, e.code

    except TenantNotFound as e:
        return None, str(e), "tenant_not_found"

    except OperationalError:
        log.exception("Tenant database not reachable for tenant '%s'", tenant_id)
        return None, "Tenant database not reachable.", "tenant_db_unreachable"

    except Exception:
        log.exception("Assigning '%s' to '%s' failed for tenant '%s'", member_id, machine_id, tenant_id)
        return None, "Internal error.", "internal_error"


def _apply_unassignment(engine: Engine, tenant_id: str, member_id: str, machine_id: str) -> dict:
    with Session(engine) as db:
        assignment = db.get(CrewAssignmentModel, (member_id, machine_id))
        if assignment is None or assignment.tenant_id != tenant_id:
            raise CrewRejected("assignment_not_found", f"'{member_id}' is not assigned to '{machine_id}'.")
        db.delete(assignment)
        db.commit()
        return {"member_id": member_id, "machine_id": machine_id}


def unassign_member(tenant_id: str, member_id: str, machine_id: str) -> tuple[dict | None, str | None, str | None]:
    """-> (removed assignment, error_reason, error_code). error_code: assignment_not_found,
    tenant_not_found, tenant_db_unreachable, internal_error."""
    try:
        removed = run_in_tenant(tenant_id, lambda engine: _apply_unassignment(engine, tenant_id, member_id, machine_id))
        return removed, None, None

    except CrewRejected as e:
        return None, e.reason, e.code

    except TenantNotFound as e:
        return None, str(e), "tenant_not_found"

    except OperationalError:
        log.exception("Tenant database not reachable for tenant '%s'", tenant_id)
        return None, "Tenant database not reachable.", "tenant_db_unreachable"

    except Exception:
        log.exception("Unassigning '%s' from '%s' failed for tenant '%s'", member_id, machine_id, tenant_id)
        return None, "Internal error.", "internal_error"


def _apply_requirement(engine: Engine, tenant_id: str, machine_id: str, level: int) -> dict:
    with Session(engine) as db:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:m))"), {"m": machine_id})
        if not _machine_exists(db, tenant_id, machine_id):
            raise CrewRejected("machine_not_found", f"Machine '{machine_id}' not found.")

        requirement = db.get(MachineRequirementModel, machine_id)
        old_level = requirement.min_clearance_level if requirement else 1
        if level > old_level:  # lowering never breaks a rule
            assigned = db.scalars(
                select(CrewMemberModel)
                .join(CrewAssignmentModel, CrewAssignmentModel.member_id == CrewMemberModel.member_id)
                .where(CrewAssignmentModel.machine_id == machine_id, CrewMemberModel.archived_at.is_(None))
                .order_by(CrewMemberModel.name)
            ).all()
            blocking = [
                f"{m.name} ({m.member_id})" for m in assigned
                if m.clearance_level < level or (m.zone == "training" and level >= TRAINING_BLOCKED_FROM_LEVEL)
            ]
            if blocking:
                raise CrewRejected("requirement_conflict",
                                   f"Level {level} is not possible while assigned: {', '.join(blocking)}.")

        if requirement is None:
            db.add(MachineRequirementModel(machine_id=machine_id, tenant_id=tenant_id, min_clearance_level=level))
        else:
            requirement.min_clearance_level = level
        db.commit()
        return {"machine_id": machine_id, "min_clearance_level": level}


def set_machine_requirement(tenant_id: str, machine_id: str, level: int) -> tuple[dict | None, str | None, str | None]:
    """-> (requirement, error_reason, error_code). error_code: invalid_requirement, machine_not_found,
    requirement_conflict, tenant_not_found, tenant_db_unreachable, internal_error."""
    if not isinstance(level, int) or isinstance(level, bool) or not 1 <= level <= 4:
        return None, "'min_clearance_level' must be a whole number from 1 to 4.", "invalid_requirement"
    try:
        requirement = run_in_tenant(tenant_id, lambda engine: _apply_requirement(engine, tenant_id, machine_id, level))
        return requirement, None, None

    except CrewRejected as e:
        return None, e.reason, e.code

    except TenantNotFound as e:
        return None, str(e), "tenant_not_found"

    except OperationalError:
        log.exception("Tenant database not reachable for tenant '%s'", tenant_id)
        return None, "Tenant database not reachable.", "tenant_db_unreachable"

    except Exception:
        log.exception("Setting the requirement of '%s' failed for tenant '%s'", machine_id, tenant_id)
        return None, "Internal error.", "internal_error"
