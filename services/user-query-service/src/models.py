"""
SQLAlchemy models for user-query-service (READ ONLY, the tables belong to user-command-service).
"""
from __future__ import annotations

from sqlalchemy import Boolean, Column, DateTime, String
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class _UserColumns:
    user_id = Column(String(36), primary_key=True)
    email = Column(String(254), nullable=False)  # always lower case
    name = Column(String(255), nullable=False)
    role = Column(String(32), nullable=False)
    status = Column(String(32), nullable=False)
    password_hash = Column(String(255), nullable=False)
    must_change_password = Column(Boolean, nullable=False)
    archived_at = Column(DateTime(timezone=True))  # set on delete, the row is kept


class TenantUserModel(_UserColumns, Base):
    """Users of one customer, in the tenant DB."""

    __tablename__ = "users"


class SystemUserModel(_UserColumns, Base):
    """super_admin accounts, in system_db."""

    __tablename__ = "system_users"


class _SessionColumns:
    session_id = Column(String(36), primary_key=True)
    user_id = Column(String(36), nullable=False)
    secret_hash = Column(String(64), nullable=False)
    workplace_id = Column(String(36))
    expires_at = Column(DateTime(timezone=True), nullable=False)


class TenantSessionModel(_SessionColumns, Base):
    __tablename__ = "user_sessions"


class SystemSessionModel(_SessionColumns, Base):
    __tablename__ = "system_user_sessions"
