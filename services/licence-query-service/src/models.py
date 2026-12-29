"""
SQLAlchemy models for licence-query-service (READ ONLY, the tables belong to licence-command-service).
"""
from __future__ import annotations

from sqlalchemy import Column, DateTime, Integer, String
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class LicenceModel(Base):
    __tablename__ = "licences"

    tenant_id = Column(String(255), primary_key=True)
    key_issued_at = Column(DateTime(timezone=True), nullable=False)
    max_workplaces = Column(Integer, nullable=False)
    status = Column(String(32), nullable=False)


class WorkplaceModel(Base):
    __tablename__ = "workplaces"

    workplace_id = Column(String(36), primary_key=True)
    tenant_id = Column(String(255), nullable=False)
    name = Column(String(255), nullable=False)
    secret_hash = Column(String(64), nullable=False)
    activated_at = Column(DateTime(timezone=True), nullable=False)
    released_at = Column(DateTime(timezone=True))  # set on release, the row is kept
