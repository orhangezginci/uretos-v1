"""
SQLAlchemy model for machine_states time-series data.
"""
from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import DateTime, Float, Integer, String, Boolean
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class MachineStateModel(Base):
    __tablename__ = "machine_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Teil des Schlüssels: ohne die Zeit darin kann TimescaleDB die Tabelle nicht nach Zeit aufteilen
    time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        primary_key=True,
        default=lambda: datetime.now(timezone.utc),
        nullable=False
    )
    tenant_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    machine_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)


class TelemetryModel(Base):
    __tablename__ = "telemetry"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False
    )
    tenant_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    machine_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    parts_produced: Mapped[int | None] = mapped_column(Integer, nullable=True)
    spindle_rotating: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    operation_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    power_on_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    machinery_item_state: Mapped[str | None] = mapped_column(String, nullable=True)
    machinery_operation_mode: Mapped[str | None] = mapped_column(String, nullable=True)