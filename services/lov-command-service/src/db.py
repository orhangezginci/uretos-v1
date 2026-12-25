"""
Database access for lov-command-service.

The `lov` table lives in system_db and is created at startup if it does not exist.
"""
from __future__ import annotations

import os

from sqlalchemy import create_engine

from models import LovModel

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)

_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True)


def init_db() -> None:
    LovModel.__table__.create(bind=_engine, checkfirst=True)
