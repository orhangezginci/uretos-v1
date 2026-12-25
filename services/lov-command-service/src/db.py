"""
Database access for lov-command-service.

The `lov` table lives in system_db and is created at startup if it does not exist.
"""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import insert

from models import LovModel
from seed import default_rows

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)

_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True)


def init_db() -> None:
    LovModel.__table__.create(bind=_engine, checkfirst=True)
    # Adds missing default values only; existing rows are never overwritten.
    statement = insert(LovModel).on_conflict_do_nothing(constraint="uq_lov_type_group_language")
    with _engine.begin() as conn:
        conn.execute(statement, list(default_rows()))
