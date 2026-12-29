"""
Database operations for timescale-writer-service using SQLAlchemy ORM.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from models import MachineStateModel, TelemetryModel

logger = logging.getLogger("timescale-writer.db")

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)

SCHEMA_RETRY_ATTEMPTS = int(os.environ.get("TENANT_DB_RETRY_ATTEMPTS", "6"))
SCHEMA_RETRY_DELAY_SECONDS = float(os.environ.get("TENANT_DB_RETRY_DELAY_SECONDS", "2"))

# Zwei Writer dürfen die Tabelle nicht gleichzeitig umbauen
_SCHEMA_LOCK_KEY = 724_002

_system_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True)
_tenant_engines: dict[str, Engine] = {}


class TenantNotFound(RuntimeError):
    pass


def init_db() -> None:
    """Verifiziert die Erreichbarkeit der System-DB."""
    with _system_engine.connect() as conn:
        conn.execute(text("SELECT 1"))


def _make_states_hypertable(engine: Engine) -> None:
    """Macht machine_states zur Hypertable, auch wenn sie noch den alten Schlüssel (nur id) und schon Daten hat.
    Alles in einer Transaktion: Geht etwas schief, bleibt die Tabelle, wie sie war."""
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK_KEY})
        key = inspect(conn).get_pk_constraint("machine_states")
        if "time" not in key["constrained_columns"]:
            logger.info("machine_states: Schlüssel wird um die Zeit erweitert, Daten bleiben erhalten")
            name = engine.dialect.identifier_preparer.quote(key["name"])
            conn.execute(text(f"ALTER TABLE machine_states DROP CONSTRAINT {name}, ADD PRIMARY KEY (id, time)"))
        conn.execute(text("SELECT create_hypertable('machine_states', 'time', if_not_exists => TRUE, migrate_data => TRUE)"))


def _ensure_tenant_schema(engine: Engine, tenant_id: str) -> None:
    """Legt machine_states mit Index an und macht daraus eine Hypertable."""
    for attempt in range(1, SCHEMA_RETRY_ATTEMPTS + 1):
        try:
            with engine.begin() as conn:
                conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK_KEY})
                MachineStateModel.__table__.create(bind=conn, checkfirst=True)
                conn.execute(text("""
                    CREATE INDEX IF NOT EXISTS idx_machine_states_latest
                    ON machine_states (tenant_id, machine_id, time DESC);
                """))
            try:
                _make_states_hypertable(engine)
            except OperationalError:
                raise
            except Exception:
                # Als normale Tabelle funktioniert sie weiter: lieber so speichern als Statuswechsel verlieren
                logger.exception("machine_states von '%s' ist keine Hypertable, sie wird normal weiter genutzt", tenant_id)
            return
        except OperationalError:
            if attempt == SCHEMA_RETRY_ATTEMPTS:
                raise
            logger.warning(
                "Tenant DB of '%s' not ready (attempt %d/%d), retrying...",
                tenant_id, attempt, SCHEMA_RETRY_ATTEMPTS,
            )
            time.sleep(SCHEMA_RETRY_DELAY_SECONDS)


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
    
    engine = create_engine(url, pool_pre_ping=True)
    _ensure_tenant_schema(engine, tenant_id)

    _tenant_engines[tenant_id] = engine
    logger.info("Tenant engine for '%s' ready via SQLAlchemy ORM", tenant_id)
    return engine


def insert_machine_state(tenant_id: str, machine_id: str, status: str, error_code: str | None, at: datetime) -> None:
    """Schreibt Maschinenzustände typsicher über eine SQLAlchemy Session.

    Nur schreiben, wenn sich Status oder error_code zum letzten DB-Eintrag
    der Maschine geaendert haben. Damit landen keine aufeinanderfolgenden
    Dubletten (gleicher Status wie zuletzt) in machine_states.
    """
    engine = _get_tenant_engine(tenant_id)
    with Session(engine) as session:
        last = (
            session.query(MachineStateModel)
            .filter_by(tenant_id=tenant_id, machine_id=machine_id)
            .order_by(MachineStateModel.time.desc())
            .first()
        )
        if last is not None and last.status == status and last.error_code == error_code:
            return
        state = MachineStateModel(
            time=at,
            tenant_id=tenant_id,
            machine_id=machine_id,
            status=status,
            error_code=error_code,
        )
        session.add(state)
        session.commit()


def ensure_telemetry_table(tenant_id: str) -> None:
    """Erstellt die telemetry-Tabelle und konfiguriert sie als Hypertable (falls noch nicht vorhanden)."""
    engine = _get_tenant_engine(tenant_id)
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS telemetry (
                id SERIAL,
                time TIMESTAMPTZ NOT NULL DEFAULT now(),
                tenant_id TEXT NOT NULL,
                machine_id TEXT NOT NULL,
                temperature REAL,
                parts_produced BIGINT,
                spindle_rotating BOOLEAN,
                operation_hours REAL,
                power_on_hours REAL,
                machinery_item_state TEXT,
                machinery_operation_mode TEXT,
                PRIMARY KEY (id, time)
            )
        """))
        conn.execute(text("SELECT create_hypertable('telemetry', 'time', if_not_exists => TRUE);"))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_telemetry_latest
            ON telemetry (tenant_id, machine_id, time DESC);
        """))


def insert_telemetry(
    tenant_id: str,
    machine_id: str,
    at: datetime,
    temperature: float | None = None,
    parts_produced: int | None = None,
    spindle_rotating: bool | None = None,
    operation_hours: float | None = None,
    power_on_hours: float | None = None,
    machinery_item_state: str | None = None,
    machinery_operation_mode: str | None = None,
) -> None:
    """Schreibt Telemetriedaten typsicher über eine SQLAlchemy Session."""
    engine = _get_tenant_engine(tenant_id)
    ensure_telemetry_table(tenant_id)
    with Session(engine) as session:
        row = TelemetryModel(
            time=at,
            tenant_id=tenant_id,
            machine_id=machine_id,
            temperature=temperature,
            parts_produced=parts_produced,
            spindle_rotating=spindle_rotating,
            operation_hours=operation_hours,
            power_on_hours=power_on_hours,
            machinery_item_state=machinery_item_state,
            machinery_operation_mode=machinery_operation_mode,
        )
        session.add(row)
        session.commit()
