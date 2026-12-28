from __future__ import annotations

from sqlalchemy import Column, DateTime, Float, Integer, String, Boolean
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class MachineStateModel(Base):
    __tablename__ = "machine_states"

    id = Column(Integer, primary_key=True, autoincrement=True)
    machine_id = Column(String(255), nullable=False)
    status = Column(String(50), nullable=False)
    error_code = Column(String(50))
    time = Column(DateTime(timezone=True), nullable=False)


class TelemetryModel(Base):
    __tablename__ = "telemetry"

    id = Column(Integer, primary_key=True, autoincrement=True)
    machine_id = Column(String(255), nullable=False)
    tenant_id = Column(String(255), nullable=False, index=True)
    time = Column(DateTime(timezone=True), nullable=False)
    temperature = Column(Float, nullable=True)
    parts_produced = Column(Integer, nullable=True)
    spindle_rotating = Column(Boolean, nullable=True)
    operation_hours = Column(Float, nullable=True)
    power_on_hours = Column(Float, nullable=True)
    machinery_item_state = Column(String, nullable=True)
    machinery_operation_mode = Column(String, nullable=True)