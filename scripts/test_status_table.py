"""Tests that machine_states becomes a time-series table (hypertable): new, already filled, and when it is impossible.

Uses the real code of the history writer and query service on an empty database of its own. Run it with
scripts/test_status_table.sh.
If TEST_COPY names a file with copied rows of a machine_states table, that copy is converted as well.
"""
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

ROOT, URL = os.environ.get("SERVICES_DIR", "/services"), make_url(os.environ["TEST_DB_URL"])
logging.disable(logging.CRITICAL)
failed = 0
NOW = datetime.now(timezone.utc)
OLD_TABLE = """CREATE TABLE machine_states (id SERIAL PRIMARY KEY, machine_id VARCHAR(255) NOT NULL, box_id VARCHAR(255),
    tenant_id VARCHAR(255) NOT NULL, status VARCHAR(50) NOT NULL, error_code VARCHAR(50), time TIMESTAMPTZ NOT NULL)"""


def check(label, actual, expected):
    global failed
    failed += actual != expected
    print(f"[{'PASS' if actual == expected else 'FAIL'}] {label}" + ("" if actual == expected else f": {actual!r} != {expected!r}"))


def load(service):
    for name in ("db", "models", "periods"):
        sys.modules.pop(name, None)
    sys.path.insert(0, f"{ROOT}/{service}/src")
    try:
        import db
        return db
    finally:
        sys.path.pop(0)


writer, query = load("timescale-writer-service"), load("timescale-query-service")
engine = None
writer._get_tenant_engine = query._get_tenant_engine = lambda *_: engine


def database(name, template="template1"):
    """A new database; template0 has no TimescaleDB."""
    global engine
    admin = create_engine(URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        if inspect(conn).get_table_names():
            sys.exit("This database is not empty, nothing done.")
        conn.execute(text(f"CREATE DATABASE {name} TEMPLATE {template}"))
    admin.dispose()
    engine = create_engine(URL.set(database=name))
    if template == "template1":
        run("CREATE EXTENSION IF NOT EXISTS timescaledb")


def run(sql, **values):
    with engine.begin() as conn:
        result = conn.execute(text(sql), values)
        return [tuple(r) for r in result] if result.returns_rows else None


def rows():
    return run("SELECT id, machine_id, tenant_id, status, error_code, time FROM machine_states ORDER BY id")


def shape():
    """(hypertable?, key columns, lookup index there?)"""
    hyper = run("SELECT count(*) FROM pg_extension WHERE extname = 'timescaledb'")[0][0] and \
        run("SELECT count(*) FROM timescaledb_information.hypertables WHERE hypertable_name = 'machine_states'")[0][0]
    return (bool(hyper), inspect(engine).get_pk_constraint("machine_states")["constrained_columns"],
            "idx_machine_states_latest" in {i["name"] for i in inspect(engine).get_indexes("machine_states")})


def works(label):
    before = len(rows())
    for status in ("ok", "error", "error", "ok"):
        writer.insert_machine_state("t", "NEW", status, None, datetime.now(timezone.utc))
    check(f"{label}: changes are stored, repeats are not", ([r[3] for r in rows()[before:]], len({r[0] for r in rows()})),
          (["ok", "error", "ok"], before + 3))


GOOD = (True, ["id", "time"], True)
for _ in range(60):
    try:
        create_engine(URL).connect().close()
        break
    except Exception:
        time.sleep(1)

database("new_customer")
writer._ensure_tenant_schema(engine, "t")
check("new customer: time-series table with index", shape(), GOOD)
writer._ensure_tenant_schema(engine, "t")
check("setting it up again changes nothing", shape(), GOOD)
works("new customer")

database("old_customer")
run(OLD_TABLE)
run("""INSERT INTO machine_states (machine_id, tenant_id, status, error_code, time)
       SELECT 'M' || i % 4, 't', (ARRAY['ok','warning','error'])[1 + (i / 4) % 3], NULL,
              cast(:now AS timestamptz) - make_interval(hours => (i / 4) * 3) FROM generate_series(0, 1999) i""", now=NOW)
before, periods = rows(), query.get_machine_periods("t", "M1", 48, NOW)
history = query.get_machine_history("t", "M1", 30)
threads = [threading.Thread(target=writer._ensure_tenant_schema, args=(engine, "t")) for _ in range(3)]
[t.start() for t in threads], [t.join() for t in threads]
check("old table, three writers at once: converted", shape(), GOOD)
check("every row is still there, unchanged", (len(before), rows() == before), (2000, True))
check("history and status bar are the same", (query.get_machine_history("t", "M1", 30), query.get_machine_periods("t", "M1", 48, NOW)), (history, periods))
check("it is split by time", run("SELECT num_chunks > 5 FROM timescaledb_information.hypertables")[0][0], True)
works("old table")
before = rows()
run("ALTER TABLE machine_states SET (timescaledb.compress, timescaledb.compress_segmentby = 'tenant_id, machine_id', timescaledb.compress_orderby = 'time DESC')")
packed = run("SELECT count(compress_chunk(c)) FROM show_chunks('machine_states', older_than => INTERVAL '14 days') c")[0][0]
check("old parts can be compressed, all rows stay readable", (packed > 5, rows() == before), (True, True))

database("blocked")
run(OLD_TABLE)
run("CREATE UNIQUE INDEX only_id ON machine_states (id)")
run("INSERT INTO machine_states (machine_id, tenant_id, status, time) VALUES ('M', 't', 'ok', now())")
before = rows()
writer._ensure_tenant_schema(engine, "t")
check("conversion fails half way: table as before, plus index", (shape(), rows() == before), ((False, ["id"], True), True))
works("conversion failed")

database("no_timescale", "template0")
writer._ensure_tenant_schema(engine, "t")
check("without TimescaleDB: a normal table", shape(), (False, ["id", "time"], True))
works("without TimescaleDB")

if copy := os.environ.get("TEST_COPY"):
    database("live_copy")
    run(OLD_TABLE)
    with engine.begin() as conn, open(copy) as source, conn.connection.cursor() as cursor:
        with cursor.copy("COPY machine_states (id, machine_id, box_id, tenant_id, status, error_code, time) FROM STDIN") as target:
            target.write(source.read())
    run("SELECT setval('machine_states_id_seq', (SELECT max(id) FROM machine_states))")
    before = rows()
    start = time.monotonic()
    writer._ensure_tenant_schema(engine, "t")
    print(f"copy: {len(before)} rows in {time.monotonic() - start:.2f} s")
    check("copy of a real table: converted, every row unchanged", (shape(), rows() == before), (GOOD, True))
    works("copy")
sys.exit(1 if failed else 0)
