"""Tests when the stream service calls a machine online, offline or unknown. No network, changes nothing.

  docker exec -i uretos-shopfloor-bff-api python - < scripts/test_machine_online.py
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.environ.get("SERVICE_DIR", os.getcwd()))
import main as bff  # noqa: E402

failed = 0
now = datetime.now(timezone.utc)
ago = lambda seconds: now - timedelta(seconds=seconds)


def check(label, actual, expected):
    global failed
    failed += actual != expected
    print(f"[{'PASS' if actual == expected else 'FAIL'}] {label}" + ("" if actual == expected else f": {actual!r} != {expected!r}"))


def online(last_seen, feed):
    return bff.machine_online(last_seen and ago(last_seen).isoformat(), feed and ago(feed), now)


limit = bff.MACHINE_OFFLINE_SECONDS
check("live data just now: online", online(1, 3600), True)
check("a gap below the limit: still online", online(limit - 1, 3600), True)
check("no data for longer than the limit: offline", online(limit + 1, 3600), False)
check("never sent anything: offline", online(None, 3600), False)
check("service just started: not known yet", online(None, 5), None)
check("RabbitMQ is not connected: not known", online(limit * 5, None), None)
check("RabbitMQ just reconnected: not known yet", online(limit * 5, 5), None)
check("data right after the reconnect: online", online(1, 5), True)

T = "test-tenant"
status, telemetry, feed = bff.StatusCache(), bff.TelemetryCache(), bff.EventFeed()
feed.connected_since = ago(3600)
status.set(T, "A", "error", "E42", "2026-01-01T00:00:00Z")
telemetry.set(T, "A", {"status": "ok", "temperature": 40})
telemetry.set(T, "B", {"status": "error", "error_code": "E7"})
telemetry.set(T, "C", {"temperature": 40})
telemetry._data[(T, "A")]["updated_at"] = ago(limit + 60).isoformat()
view = bff.build_overview(T, [{"box_id": "b", "hardware_id": "box", "tenant_id": T, "status": "paired"}],
                          [{"machine_id": i, "name": i, "box_id": "b"} for i in "ABCD"], None, status, telemetry, feed)
machines = {m["machine_id"]: m for m in view["boxes"][0]["machines"]}
fields = lambda i: tuple(machines[i][k] for k in ("online", "status", "error_code"))
check("offline keeps the last reported status", fields("A"), (False, "error", "E42"))
check("it also says when the machine was last seen", machines["A"]["last_seen_at"], ago(limit + 60).isoformat())
check("no status change seen: status from the live data", fields("B"), (True, "error", "E7"))
check("live data without a status: status unknown, not ok", fields("C"), (True, None, None))
check("nothing known: offline and status unknown, not ok", fields("D"), (False, None, None))
sys.exit(1 if failed else 0)
