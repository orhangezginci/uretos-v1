"""
SQLAlchemy models for lov-command-service.

`lov` (list of values) lives in system_db. One row per value and language;
rows with the same lov_type and group_id are translations of the same entry.
"""
from __future__ import annotations

from sqlalchemy import Column, Integer, String, UniqueConstraint
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class LovModel(Base):
    __tablename__ = "lov"

    id = Column(Integer, primary_key=True, autoincrement=True)
    lov_type = Column(String(64), nullable=False)       # e.g. "crew_role"
    value = Column(String(255), nullable=False)         # text in one language
    sort_order = Column(Integer, nullable=False, server_default="0")
    group_id = Column(Integer, nullable=False)          # same entry across languages
    language_code = Column(String(8), nullable=False)   # e.g. "en", "de"

    __table_args__ = (
        UniqueConstraint("lov_type", "group_id", "language_code", name="uq_lov_type_group_language"),
    )
