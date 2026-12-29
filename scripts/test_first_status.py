"""Tests that the status history of a new machine starts with a status it really reported.

Uses the real code of the three services on an empty database of its own. Never point it at a real one:
it refuses a database that already has tables. How to run it: see scripts/test_first_status.sh
"""
import importlib.util
import os
import sys
import time
from datetime import datetime, timezone

from sqlalchemy import create_engine, inspect, text

ROOT = os.environ.get("SERVICES_DIR", "/services")
URL = os.environ["TEST_DB_URL"]
failed = 0


def check(label, actual, expected):
    global failed
    failed += actual != expected
    print(f"[{'PASS' if actual == expected else 'FAIL'}] {label}" + ("" if actual == expected else f": {actual!r} != {expected!r}"))


def load(service):
    """The services use the same module names, so each one is imported on its own."""
    src = f"{ROOT}/{service}/src"
    for name in ("db", "models", "periods", "registration_rules"):
        sys.modules.pop(name, None)
    sys.path.insert(0, src)
    try:
        import db
        return db
    finally:
        sys.path.remove(src)


for _ in range(60):
    try:
        engine = create_engine(URL)
        with engine.connect():
            break
    except Exception:
        time.sleep(1)
if inspect(engine).get_table_names():
    sys.exit("This database is not empty, nothing done.")

command, writer, query = (load(s) for s in ("machine-command-service", "timescale-writer-service", "timescale-query-service"))
for service in (command, writer, query):
    service._get_tenant_engine = lambda tenant_id, *_, **__: engine


def register(name, **values):
    machine = {"name": name, "serial": f"S-{name}", "manufacturer": "ACME", "endpoint_url": "opc.tcp://x", **values}
    try:
        return command._persist_machines(engine, "box-1", "t", [machine])[0]["machine_id"]
    except Exception as exc:
        return type(exc).__name__


def stored(machine_id):
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(
            text("SELECT status, error_code FROM machine_states WHERE machine_id = :m ORDER BY time"), {"m": machine_id})]


for first in ("command service", "writer service"):
    print(f"-- the {first} touches the new database first")
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS machines, machine_states, telemetry CASCADE"))
    steps = [lambda: command._ensure_tenant_schema(engine, "t"), lambda: writer._ensure_tenant_schema(engine, "t")]
    for step in steps if first == "command service" else reversed(steps):
        step()

    silent = register("silent", status=None)
    check("a new machine is registered", silent.startswith("M-"), True)
    check("it has no history before it reports a status", stored(silent), [])
    with engine.begin() as conn:
        writer.TelemetryModel.__table__.create(bind=conn, checkfirst=True)
        conn.execute(text("INSERT INTO telemetry (time, tenant_id, machine_id, parts_produced) "
                          "SELECT now() - make_interval(secs => i * 5), 't', :m, 1 FROM generate_series(0, 60) i"), {"m": silent})
    check("with live data its status bar says unknown, not ok",
          {p["status"] for p in query.get_machine_periods("t", silent, 1)}, {"no_data", "unknown"})

    faulty = register("faulty")
    now = datetime.now(timezone.utc)
    writer.insert_machine_state("t", faulty, "error", "FAILURE", now)
    writer.insert_machine_state("t", faulty, "error", "FAILURE", datetime.now(timezone.utc))
    check("a machine that starts with a fault begins with that fault", stored(faulty), [("error", "FAILURE")])
    register("faulty")
    check("registering it again adds nothing", stored(faulty), [("error", "FAILURE")])
sys.exit(1 if failed else 0)
