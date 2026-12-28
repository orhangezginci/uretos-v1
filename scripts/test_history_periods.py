"""Tests how stored states and gaps in the telemetry become periods. No database, changes nothing.

  docker exec -i uretos-timescale-query python - < scripts/test_history_periods.py
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.environ.get("SERVICE_DIR", os.getcwd()))
from periods import build_periods  # noqa: E402

DAY = datetime(2026, 1, 1, tzinfo=timezone.utc)
at = lambda hour: DAY + timedelta(hours=hour)
failed = 0


def check(label, states, gaps, expected, start=0, end=24):
    global failed
    result = build_periods([(at(t), s, e) for t, s, e in states], [(at(a), at(b)) for a, b in gaps], at(start), at(end))
    actual = [((p["from"] - DAY) / timedelta(hours=1), (p["to"] - DAY) / timedelta(hours=1), p["status"], p["error_code"]) for p in result]
    closed = actual[0][0] == start and actual[-1][1] == end and all(a[1] == b[0] for a, b in zip(actual, actual[1:]))
    ok = actual == expected and closed
    failed += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + ("" if ok else f": {actual!r} != {expected!r}"))


OK, ERR = (-50, "ok", None), (10, "error", "E1")
check("one old state covers the whole time", [OK], [], [(0, 24, "ok", None)])
check("a change splits it", [OK, ERR], [], [(0, 10, "ok", None), (10, 24, "error", "E1")])
check("no data in the middle, then the last status again", [OK], [(5, 6)], [(0, 5, "ok", None), (5, 6, "no_data", None), (6, 24, "ok", None)])
check("no data hides a change, which applies afterwards", [OK, ERR], [(9, 12)], [(0, 9, "ok", None), (9, 12, "no_data", None), (12, 24, "error", "E1")])
check("still no data now", [OK], [(20, 24)], [(0, 20, "ok", None), (20, 24, "no_data", None)])
check("gap that began before the window", [OK], [(-3, 2)], [(0, 2, "no_data", None), (2, 24, "ok", None)])
check("no data at all", [OK], [(-24, 24)], [(0, 24, "no_data", None)])
check("gap outside the window is ignored", [OK], [(-5, -4), (30, 31)], [(0, 24, "ok", None)])
check("data but no known status", [], [], [(0, 24, "unknown", None)])
check("status known only later", [ERR], [], [(0, 10, "unknown", None), (10, 24, "error", "E1")])
check("other error code is a new period", [OK, ERR, (11, "error", "E2")], [], [(0, 10, "ok", None), (10, 11, "error", "E1"), (11, 24, "error", "E2")])
check("repeated status is one period", [OK, (4, "ok", None)], [], [(0, 24, "ok", None)])
check("two gaps with a short sign of life", [OK], [(3, 5), (6, 7)],
      [(0, 3, "ok", None), (3, 5, "no_data", None), (5, 6, "ok", None), (6, 7, "no_data", None), (7, 24, "ok", None)])
sys.exit(1 if failed else 0)
