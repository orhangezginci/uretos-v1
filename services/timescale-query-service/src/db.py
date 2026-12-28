from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import Session

from models import MachineStateModel, TelemetryModel
from periods import build_periods

log = logging.getLogger("timescale-query-service.db")

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql+psycopg://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)

# Same limit as MACHINE_OFFLINE_SECONDS in shopfloor-bff-api: live view and history should agree
NO_DATA_SECONDS = float(os.environ.get("NO_DATA_SECONDS", "90"))

_system_engine = create_engine(SYSTEM_DB_URL, pool_pre_ping=True)
_tenant_engines: dict[str, Engine] = {}


class TenantNotFound(RuntimeError):
    pass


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
    _tenant_engines[tenant_id] = engine
    log.info("Tenant engine for '%s' ready", tenant_id)
    return engine


def get_machine_history(tenant_id: str, machine_id: str, limit: int = 50) -> list[dict]:
    engine = _get_tenant_engine(tenant_id)

    if not inspect(engine).has_table("machine_states"):
        return []

    with Session(engine) as db:
        rows = (
            db.query(MachineStateModel)
            .filter_by(machine_id=machine_id)
            .order_by(MachineStateModel.time.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "time": r.time.isoformat() if r.time else None,
                "status": r.status,
                "error_code": r.error_code,
            }
            for r in rows
        ]


def get_machine_periods(tenant_id: str, machine_id: str, hours: float, end: datetime | None = None) -> list[dict]:
    """Status periods of the last `hours`, including those without telemetry (status 'no_data').
    They also change with the machine's item state and operation mode."""
    engine = _get_tenant_engine(tenant_id)
    end = end or datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)
    states, gaps, modes = [], [(start, end)], []

    with Session(engine) as db:
        if inspect(engine).has_table("machine_states"):
            S = MachineStateModel
            of_machine = db.query(S.time, S.status, S.error_code).filter(S.machine_id == machine_id)
            before = of_machine.filter(S.time <= start).order_by(S.time.desc()).first()
            within = of_machine.filter(S.time > start, S.time < end).order_by(S.time).all()
            states = [tuple(r) for r in ([before] if before else []) + within]

        if inspect(engine).has_table("telemetry"):
            # The window's edges count as rows of their own: a gap can begin before the window or still be open
            gaps = [tuple(r) for r in db.execute(text("""
                WITH seen AS (
                    SELECT coalesce(max(time), :start - interval '1 day') AS time FROM telemetry
                    WHERE tenant_id = :tenant AND machine_id = :machine AND time <= :start
                    UNION ALL
                    SELECT time FROM telemetry
                    WHERE tenant_id = :tenant AND machine_id = :machine AND time > :start AND time < :end
                    UNION ALL
                    SELECT :end
                )
                SELECT since, time FROM (SELECT time, lag(time) OVER (ORDER BY time) AS since FROM seen) s
                WHERE time - since > make_interval(secs => :limit)
                ORDER BY time
            """), {"tenant": tenant_id, "machine": machine_id, "start": start, "end": end, "limit": NO_DATA_SECONDS})]
            # Only the changes; rows without a state say nothing about it
            modes = [tuple(r) for r in db.execute(text("""
                WITH known AS (
                    (SELECT time, machinery_item_state AS item, machinery_operation_mode AS mode FROM telemetry
                     WHERE tenant_id = :tenant AND machine_id = :machine AND time <= :start
                       AND machinery_item_state IS NOT NULL
                     ORDER BY time DESC LIMIT 1)
                    UNION ALL
                    SELECT time, machinery_item_state, machinery_operation_mode FROM telemetry
                    WHERE tenant_id = :tenant AND machine_id = :machine AND time > :start AND time < :end
                      AND machinery_item_state IS NOT NULL
                )
                SELECT time, item, mode FROM (
                    SELECT *, lag(item) OVER w AS last_item, lag(mode) OVER w AS last_mode
                    FROM known WINDOW w AS (ORDER BY time)
                ) k
                WHERE (item, mode) IS DISTINCT FROM (last_item, last_mode)
                ORDER BY time
            """), {"tenant": tenant_id, "machine": machine_id, "start": start, "end": end})]

    return [
        {**p, "from": p["from"].isoformat(), "to": p["to"].isoformat()}
        for p in build_periods(states, gaps, start, end, modes)
    ]


def get_telemetry_history(tenant_id: str, machine_id: str, limit: int = 50) -> list[dict]:
    engine = _get_tenant_engine(tenant_id)

    if not inspect(engine).has_table("telemetry"):
        return []

    with Session(engine) as db:
        rows = (
            db.query(TelemetryModel)
            .filter_by(machine_id=machine_id)
            .order_by(TelemetryModel.time.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "time": r.time.isoformat() if r.time else None,
                "temperature": r.temperature,
                "parts_produced": r.parts_produced,
                "spindle_rotating": r.spindle_rotating,
                "operation_hours": r.operation_hours,
                "power_on_hours": r.power_on_hours,
                "machinery_item_state": r.machinery_item_state,
                "machinery_operation_mode": r.machinery_operation_mode,
            }
            for r in rows
        ]