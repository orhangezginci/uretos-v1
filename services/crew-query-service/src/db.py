"""
Database access for crew-query-service (READ ONLY).

system-postgres resolves tenant_id -> connection info; the crew tables live in the tenant DB
and are created by crew-command-service. A stale cached engine is rebuilt once.
"""
from __future__ import annotations

import logging
import os

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from models import CrewAssignmentModel, CrewMemberModel, MachineRequirementModel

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


def _read_crew(engine: Engine) -> dict:
    # Tables that do not exist yet: nothing has been stored for this tenant.
    tables = set(inspect(engine).get_table_names())
    if CrewMemberModel.__tablename__ not in tables:
        return {"members": [], "requirements": []}
    statement = (
        select(CrewMemberModel)
        .where(CrewMemberModel.archived_at.is_(None))
        .order_by(CrewMemberModel.name, CrewMemberModel.member_id)
    )
    with Session(engine) as db:
        members = [
            {**{field: getattr(m, field) for field in _FIELDS}, "machine_ids": []} for m in db.scalars(statement)
        ]

        if CrewAssignmentModel.__tablename__ in tables:
            machine_ids = {m["member_id"]: m["machine_ids"] for m in members}
            for assignment in db.scalars(select(CrewAssignmentModel).order_by(CrewAssignmentModel.machine_id)):
                if assignment.member_id in machine_ids:
                    machine_ids[assignment.member_id].append(assignment.machine_id)

        requirements = []
        if MachineRequirementModel.__tablename__ in tables:
            requirements = [
                {"machine_id": r.machine_id, "min_clearance_level": r.min_clearance_level}
                for r in db.scalars(select(MachineRequirementModel).order_by(MachineRequirementModel.machine_id))
            ]
        return {"members": members, "requirements": requirements}


def read_crew(tenant_id: str) -> dict:
    """-> members: everyone not archived, sorted by name, each with `machine_ids`;
    requirements: the machines with a required clearance level (all others: level 1)."""
    try:
        return _read_crew(_get_tenant_engine(tenant_id))
    except OperationalError:
        log.warning("Tenant DB access failed for '%s' - dropping cached engine and retrying once", tenant_id)
        engine = _tenant_engines.pop(tenant_id, None)
        if engine is not None:
            engine.dispose()
        return _read_crew(_get_tenant_engine(tenant_id))
