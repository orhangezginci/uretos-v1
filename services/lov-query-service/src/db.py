"""
Database access for lov-query-service (READ ONLY).

The `lov` table lives in system_db; lov-command-service creates and fills it.
"""
from __future__ import annotations

import os

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from models import LovModel

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)

_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True)


def list_values(lov_type: str, language_code: str) -> list[dict]:
    """Values of one list in one language, in display order. `id` is the language independent group_id."""
    statement = (
        select(LovModel)
        .where(LovModel.lov_type == lov_type, LovModel.language_code == language_code)
        .order_by(LovModel.sort_order, LovModel.group_id)
    )
    with Session(_engine) as db:
        return [{"id": row.group_id, "value": row.value} for row in db.scalars(statement)]
