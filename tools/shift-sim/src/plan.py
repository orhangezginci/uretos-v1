"""
Tagesplan einer simulierten Maschine: was laeuft wann, und wie warm ist sie dabei.

Reine Berechnung ohne Uhr und Netzwerk. Der Plan haengt nur von Profil, Seed, Maschine und Datum ab: ein Neustart
des Programms setzt denselben Tag an derselben Stelle fort, und derselbe Seed ergibt immer dieselbe Schicht.
"""
from __future__ import annotations

import math
import random
import zlib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Berlin")

# Art -> (DeviceHealth, ItemState, OperationMode, Zieltemperatur in °C); None = je Warnung verschieden
KINDS = {
    "production":   ("NORMAL", "Executing", "Processing", 46.0),
    "setup":        ("NORMAL", "NotExecuting", "Setup", 32.0),
    "break":        ("NORMAL", "NotExecuting", "None", 27.0),
    "shift_change": ("NORMAL", "NotExecuting", "None", 30.0),
    "warning":      (None, "Executing", "Processing", 53.0),
    "overheating":  ("OFF_SPEC", "Executing", "Processing", 72.0),  # kuendigt eine Stoerung an
    "fault":        ("FAILURE", "NotExecuting", "Processing", 28.0),
    "maintenance":  ("MAINTENANCE_REQUIRED", "OutOfService", "None", 24.0),
}
WARNINGS = ("CHECK_FUNCTION", "OFF_SPEC", "MAINTENANCE_REQUIRED")
AMBIENT_C = 24.0
# Zeitkonstante der Erwaermung in s: im Demo-Profil muss sie zu den kurzen Phasen passen
TAU = {"realistic": 720.0, "demo": 50.0}


@dataclass(frozen=True)
class Phase:
    start: datetime
    end: datetime
    kind: str
    health: str

    @property
    def state(self) -> dict:
        _, item, mode, _ = KINDS[self.kind]
        return {"device_health": self.health, "machinery_item_state": item, "machinery_operation_mode": mode}


def _rng(*parts) -> random.Random:
    return random.Random(zlib.crc32(":".join(str(p) for p in parts).encode()))


def _phase(start: datetime, end: datetime, kind: str, rng: random.Random) -> Phase:
    return Phase(start, end, kind, KINDS[kind][0] or rng.choice(WARNINGS))


def _fill(events: list[Phase], start: datetime, end: datetime) -> list[Phase]:
    """Zwischen den Ereignissen wird produziert: lueckenloser Plan von start bis end."""
    result, at = [], start
    for e in sorted(events, key=lambda p: p.start):
        if e.start > at:
            result.append(Phase(at, e.start, "production", "NORMAL"))
        result.append(e)
        at = e.end
    if at < end:
        result.append(Phase(at, end, "production", "NORMAL"))
    return result


def _realistic(day: date, start: datetime, end: datetime, rng: random.Random, machine: str) -> list[Phase]:
    minutes = lambda lo, hi: timedelta(minutes=rng.uniform(lo, hi))
    local = lambda hour, minute=0: datetime.combine(day, time(hour, minute), ZONE).astimezone(start.tzinfo)
    # Pausen versetzt, damit nicht die ganze Halle gleichzeitig steht (je Maschine jeden Tag gleich)
    offset = timedelta(minutes=15 * _rng("break", machine).randrange(4))
    events = [_phase(local(h), local(h) + timedelta(minutes=10), "shift_change", rng) for h in (6, 14, 22)]
    events += [_phase(local(h) + offset, local(h) + offset + timedelta(minutes=30), "break", rng) for h in (2, 9, 17)]

    margin = timedelta(minutes=5)

    def place(*steps: tuple[str, timedelta]) -> None:
        """Setzt die Schritte hintereinander an eine freie Stelle; findet sich keine, entfallen sie."""
        length = sum((d for _, d in steps), timedelta())
        for _ in range(50):
            at = start + (end - start - length) * rng.random()
            if all(at - margin >= e.end or at + length + margin <= e.start for e in events):
                for kind, duration in steps:
                    events.append(_phase(at, at + duration, kind, rng))
                    at += duration
                return

    if rng.random() < 1 / 14:
        place(("maintenance", minutes(60, 120)))
    if rng.random() < 0.65:
        fault = ("fault", minutes(5, 45))
        place(("overheating", minutes(15, 30)), fault) if rng.random() < 0.5 else place(fault)
    for _ in range(rng.randint(3, 6)):
        place(("setup", minutes(15, 40)))
    for _ in range(rng.randint(2, 5)):
        place(("warning", minutes(5, 30)))
    return _fill(events, start, end)


def _demo(start: datetime, end: datetime, rng: random.Random) -> list[Phase]:
    """Alle paar Minuten ein anderes Ereignis; keines faellt weg, die Reihenfolge wechselt in jeder Runde."""
    seconds = lambda lo, hi: timedelta(seconds=rng.uniform(lo, hi))
    events, at = [], start
    while at < end:
        for kind in rng.sample(["setup", "break", "warning", "fault"], 4):
            at += seconds(90, 240)
            steps = [(kind, seconds(60, 120))]
            if kind == "fault" and rng.random() < 0.5:
                steps.insert(0, ("overheating", seconds(60, 100)))
            for step, duration in steps:
                stop = min(at + duration, end)
                if at < stop:
                    events.append(_phase(at, stop, step, rng))
                at = stop
    return _fill(events, start, end)


@lru_cache(maxsize=512)
def day_plan(profile: str, seed: int, machine: str, day: date) -> tuple[Phase, ...]:
    """Lueckenloser Plan eines Kalendertags in Werkszeit (23 bis 25 h, je nach Zeitumstellung)."""
    utc = ZoneInfo("UTC")
    start = datetime.combine(day, time(), ZONE).astimezone(utc)
    end = datetime.combine(day + timedelta(days=1), time(), ZONE).astimezone(utc)
    rng = _rng(profile, seed, machine, day.isoformat())
    if profile == "demo":
        return tuple(_demo(start, end, rng))
    if profile == "realistic":
        return tuple(_realistic(day, start, end, rng, machine))
    raise ValueError(f"unknown profile '{profile}', allowed: {list(TAU)}")


def phase_at(profile: str, seed: int, machine: str, now: datetime) -> Phase:
    plan = day_plan(profile, seed, machine, now.astimezone(ZONE).date())
    return next(p for p in plan if p.start <= now < p.end)


def temperature_at(profile: str, seed: int, machine: str, now: datetime) -> float:
    """Naehert sich in jeder Phase deren Zieltemperatur an; gerechnet ab dem Vortag, damit Mitternacht kein Sprung ist."""
    today = now.astimezone(ZONE).date()
    offset = _rng("temperature", machine).uniform(-2.0, 2.0)
    value = AMBIENT_C
    for day in (today - timedelta(days=1), today):
        for phase in day_plan(profile, seed, machine, day):
            if phase.start >= now:
                break
            target = KINDS[phase.kind][3] + offset
            elapsed = (min(phase.end, now) - phase.start).total_seconds()
            value = target + (value - target) * math.exp(-elapsed / TAU[profile])
    noise = _rng("noise", seed, machine, int(now.timestamp())).gauss(0.0, 0.15)
    return round(value + noise, 1)
