"""
Database access for licence-query-service (READ ONLY): only system_db.
"""
from __future__ import annotations

import os

from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from models import LicenceModel, WorkplaceModel

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)

_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True, hide_parameters=True)


def _tables_exist() -> bool:
    return inspect(_engine).has_table(WorkplaceModel.__tablename__)


def read_licences(tenant_id: str | None = None) -> list[dict]:
    """The licences with their activated workplaces, of one customer or of all. Without any hash."""
    if not _tables_exist():
        return []
    licences = select(LicenceModel).order_by(LicenceModel.tenant_id)
    workplaces = select(WorkplaceModel).where(WorkplaceModel.released_at.is_(None)).order_by(
        WorkplaceModel.activated_at, WorkplaceModel.workplace_id)
    if tenant_id is not None:
        licences = licences.where(LicenceModel.tenant_id == tenant_id)
        workplaces = workplaces.where(WorkplaceModel.tenant_id == tenant_id)

    with Session(_engine) as db:
        result = {
            licence.tenant_id: {
                "tenant_id": licence.tenant_id,
                "status": licence.status,
                "max_workplaces": licence.max_workplaces,
                "used_workplaces": 0,
                "key_issued_at": licence.key_issued_at.isoformat(),
                "workplaces": [],
            }
            for licence in db.scalars(licences)
        }
        for workplace in db.scalars(workplaces):
            licence = result.get(workplace.tenant_id)
            if licence is not None:
                licence["used_workplaces"] += 1
                licence["workplaces"].append({
                    "workplace_id": workplace.workplace_id,
                    "name": workplace.name,
                    "activated_at": workplace.activated_at.isoformat(),
                })
        return list(result.values())


def read_workplace(secret_hash: str) -> dict | None:
    """The activated PC with this secret, or None if it is unknown or was released."""
    if not _tables_exist():
        return None
    statement = (
        select(WorkplaceModel, LicenceModel.status)
        .join(LicenceModel, LicenceModel.tenant_id == WorkplaceModel.tenant_id)
        .where(WorkplaceModel.secret_hash == secret_hash, WorkplaceModel.released_at.is_(None))
    )
    with Session(_engine) as db:
        row = db.execute(statement).first()
        if row is None:
            return None
        workplace, licence_status = row
        return {
            "tenant_id": workplace.tenant_id,
            "workplace_id": workplace.workplace_id,
            "name": workplace.name,
            "licence_status": licence_status,
        }
