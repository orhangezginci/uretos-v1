"""Tests the virtual shift: believable day plans, temperature, and that changes by hand win. No network.

  python3 scripts/test_virtual_shift.py
"""
import json
import logging
import sys
import threading
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools/shift-sim/src"))
from main import NORMAL, MachineShift, control_server, parse_machines  # noqa: E402
from plan import KINDS, day_plan, phase_at, temperature_at  # noqa: E402

logging.disable(logging.CRITICAL)
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" ({detail})" if detail else ""))


# ---- day plans
DAYS = [date(2026, 1, 1) + timedelta(days=i) for i in range(365)]
for profile in ("realistic", "demo"):
    plans = {(m, d): day_plan(profile, 1, m, d) for m in ("CNC-LATHE-04", "CNC-MILL-08") for d in (DAYS if profile == "realistic" else DAYS[80:95])}
    closed = all(a.end == b.start and a.start < a.end for p in plans.values() for a, b in zip(p, p[1:]))
    check(f"{profile}: no holes or overlaps", closed, f"{len(plans)} days")
    seconds, count = Counter(), Counter()
    for p in plans.values():
        for ph in p:
            seconds[ph.kind] += (ph.end - ph.start).total_seconds()
            count[ph.kind] += 1
    total = sum(seconds.values())
    print("       " + ", ".join(f"{k} {100 * v / total:.1f} % / {count[k] / len(plans):.1f} per day" for k, v in seconds.most_common()))
    if profile == "realistic":
        check("realistic: mostly production", 0.7 < seconds["production"] / total < 0.92)
        check("realistic: a fault every 1 to 2 days", 0.5 <= count["fault"] / len(plans) <= 1)
        check("clock change days have 23 and 25 hours", [round((day_plan(profile, 1, "M", d)[-1].end - day_plan(profile, 1, "M", d)[0].start).total_seconds() / 3600) for d in (date(2026, 3, 29), date(2026, 10, 25))] == [23, 25])
    else:
        check("demo: every kind of event at least every 30 minutes", all(count[k] / len(plans) >= 48 for k in ("setup", "break", "warning", "fault")))
day = DAYS[100]
check("same seed, same day", day_plan.__wrapped__("demo", 1, "M", day) == day_plan.__wrapped__("demo", 1, "M", day))
check("other seed, machine or date: other day", len({day_plan("realistic", *a) for a in ((1, "M", day), (2, "M", day), (1, "N", day), (1, "M", DAYS[101]))}) == 4)

# ---- temperature
for profile, span in (("realistic", 86400 * 14), ("demo", 86400)):
    start = datetime(2026, 5, 1, tzinfo=timezone.utc)
    step = 60 if profile == "realistic" else 5
    values = [temperature_at(profile, 1, "CNC-LATHE-04", start + timedelta(seconds=s)) for s in range(0, span, step * (1 if profile == "demo" else 5))][:5000]
    check(f"{profile}: temperature stays believable", 20 < min(values) and max(values) < 78, f"{min(values)} to {max(values)} °C")
hot = next(p for d in DAYS for p in day_plan("realistic", 1, "M", d) if p.kind == "overheating")
rise = [temperature_at("realistic", 1, "M", hot.start + (hot.end - hot.start) * f) for f in (0, 0.5, 0.99)]
check("it climbs before a fault", rise[0] + 5 < rise[1] < rise[2], f"{rise} °C")
check("and the fault follows", phase_at("realistic", 1, "M", hot.end).kind == "fault")


# ---- control: a simulator without network
class Fake:
    host = "sim"

    def __init__(self):
        self.values, self.hours, self.held, self.sets = {**NORMAL, "temperature": 39.0}, 100.0, False, []

    def state(self):
        v = self.values
        return {"device_health_name": v["device_health"], "machinery_item_state": v["machinery_item_state"], "machinery_operation_mode": v["machinery_operation_mode"],
                "temperature": v["temperature"], "auto_temp_paused": self.held, "power_on_hours": self.hours}

    def set(self, values):
        self.sets.append(values)
        self.hand(values)

    def hand(self, values):
        self.held = "temperature" in values or (self.held and not values.get("resume_auto_temp"))
        self.values.update({k: v for k, v in values.items() if k != "resume_auto_temp"})


def fresh():
    fake = Fake()
    return fake, MachineShift("CNC-LATHE-04", fake, "demo", 1, timedelta(minutes=10))


T0 = datetime(2026, 5, 1, 10, tzinfo=timezone.utc)
at = lambda s: T0 + timedelta(seconds=s)
fake, shift = fresh()
wrong = 0
for s in range(0, 3600, 5):
    shift.tick(at(s))
    want = phase_at("demo", 1, "CNC-LATHE-04", at(s)).state
    wrong += any(fake.values[k] != v for k, v in want.items())
check("follows its plan for an hour, never mistakes itself for a hand", wrong == 0 and shift.manual_until is None and len(fake.sets) == 720)
check("the machine state is only sent on change", sum("device_health" in v for v in fake.sets) < 60)

for label, change in (("status", {"device_health": "OFF_SPEC", "machinery_item_state": "OutOfService"}), ("temperature", {"temperature": 99.0})):
    fake, shift = fresh()
    shift.tick(at(0)); fake.hand(change); n = len(fake.sets)
    for s in range(5, 600, 5):
        shift.tick(at(s))
    check(f"{label} set by hand is left alone", len(fake.sets) == n and all(fake.values[k] == v for k, v in change.items()))
    shift.tick(at(606))
    check(f"{label}: the shift takes over after 10 minutes", len(fake.sets) == n + 1 and "device_health" in fake.sets[-1])

fake, shift = fresh()
shift.tick(at(0)); fake.hand({"device_health": "FAILURE"}); shift.tick(at(5)); fake.hand({"device_health": "CHECK_FUNCTION"}); shift.tick(at(500)); shift.tick(at(900))
check("a second change by hand extends the pause", fake.values["device_health"] == "CHECK_FUNCTION")
n = len(fake.sets); shift.release(at(905))
check("switching off leaves a machine under manual control alone", len(fake.sets) == n)

fake, shift = fresh()
shift.tick(at(0)); fake.hours = 50.0; fake.hand({**NORMAL, "resume_auto_temp": True}); fake.held = False; n = len(fake.sets); shift.tick(at(5))
check("a restarted simulator is no change by hand", shift.manual_until is None and len(fake.sets) == n + 1)
shift.release(at(10))
check("switching off returns to normal running", {k: fake.values[k] for k in NORMAL} == NORMAL and not fake.held)
fake, shift = fresh()
shift.tick(at(0)); fake.held = False; fake.values["temperature"] = 39.5; shift.tick(at(30))
check("the simulator's own temperature pattern is no change by hand", shift.manual_until is None)

# ---- remote control
FAULT = {"device_health": "FAILURE", "machinery_item_state": "NotExecuting", "machinery_operation_mode": "Processing"}
is_state = lambda fake, want: all(fake.values[k] == v for k, v in want.items())
planned = lambda s: phase_at("demo", 1, "CNC-LATHE-04", at(s))
quiet = next(s for s in range(0, 7200, 5) if planned(s).kind == "production" and (planned(s).end - at(s)).total_seconds() > 220)

fake, shift = fresh()
shift.tick(at(quiet)); shift.command({"mode": "manual"}, at(quiet + 1)); n = len(fake.sets)
for s in range(5, 7200, 5):
    shift.tick(at(quiet + s))
shift.release(at(quiet + 7200))
check("manual mode lasts, also when the shift is switched off", len(fake.sets) == n and shift.snapshot(at(quiet))["mode"] == "manual")
shift.command({"mode": "shift"}, at(quiet)); shift.tick(at(quiet))
check("back to shift takes over at once", len(fake.sets) == n + 1 and is_state(fake, planned(quiet).state))
fake.hand({"device_health": "OFF_SPEC"}); shift.tick(at(quiet + 5))
paused = shift.snapshot(at(quiet + 5))
shift.command({"mode": "shift"}, at(quiet + 6)); shift.tick(at(quiet + 6))
check("back to shift also ends the pause after a change by hand", paused["mode"] == "paused" and is_state(fake, NORMAL) and shift.snapshot(at(quiet + 6))["mode"] == "shift")

fake, shift = fresh()
temps = []
for s in range(0, 215, 5):
    if s == 20:
        shift.command({"fault": True}, at(quiet + s))
    shift.tick(at(quiet + s)); temps.append(fake.values["temperature"])
    if s == 100:
        during = is_state(fake, FAULT), shift.snapshot(at(quiet + s))
check("fault on demand stops the machine and is reported", during[0] and during[1]["forced"] and during[1]["phase"] == "fault")
check("it ends after 90 s and the plan goes on", is_state(fake, NORMAL) and shift.forced is None and shift.manual_until is None)
check("it cools down and warms up without a jump", min(temps) < temps[3] - 5 and temps[-1] > min(temps) + 5 and max(abs(a - b) for a, b in zip(temps[3:], temps[4:])) < 3, f"{temps[3]}, {min(temps)}, {temps[-1]} °C")
shift.command({"fault": True}, at(quiet)); shift.tick(at(quiet)); shift.command({"fault": False}, at(quiet + 5)); shift.tick(at(quiet + 5))
check("it can be ended early", is_state(fake, NORMAL) and not shift.snapshot(at(quiet + 5))["forced"])
shift.command({"fault": True}, at(quiet)); shift.tick(at(quiet)); fake.hand(NORMAL); shift.tick(at(quiet + 5))
check("a change by hand wins over it", shift.snapshot(at(quiet + 5))["mode"] == "paused" and is_state(fake, NORMAL))

fake, shift = fresh()
server = control_server("demo", [shift], 0)
threading.Thread(target=server.serve_forever, daemon=True).start()


def call(path, body=None):
    request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


SET = "/shift/machines/CNC-LATHE-04/set"
status, body = call(SET, {"fault": True})
check("the interface applies a command at once", status == 200 and body["forced"] and is_state(fake, FAULT))
status, body = call("/shift")
check("and lists the machines", status == 200 and body["profile"] == "demo" and [(m["name"], m["simulator"], m["mode"]) for m in body["machines"]] == [("CNC-LATHE-04", "sim", "shift")])
check("wrong commands are refused", [call(SET, b)[0] for b in ({}, [], {"mode": "x"}, {"fault": 1}, {"mode": "shift", "fault": True})] == [400] * 5 and call("/shift/machines/X/set", {})[0] == 404)
call(SET, {"mode": "manual"})
check("no fault on demand in manual mode", call(SET, {"fault": True})[0] == 400)
server.shutdown()

check("machine list is read", parse_machines("A=http://x:1, B=http://y:2") == {"A": "http://x:1", "B": "http://y:2"})
check("every state is known to the simulator", all(m in ("None", "Processing", "Setup") and i in ("Executing", "NotExecuting", "OutOfService") for _, i, m, _ in KINDS.values()))
sys.exit(1 if failed else 0)
