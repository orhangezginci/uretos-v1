"""
shift-sim: laesst simulierte Maschinen von selbst durch einen Arbeitstag laufen (nur fuer Entwicklung und Demo).

Steuert ausschliesslich die Control-Schnittstelle der OPC-UA-Simulatoren (/opc/machines/<Name>/state|set); echte
Maschinen haben sie nicht. Was wann passiert, steht in plan.py.

Handeingriffe (z. B. ueber tools/sim-ctrl) haben Vorrang: weicht der Zustand von dem ab, was hier zuletzt gesetzt
wurde, bleibt die Maschine MANUAL_MINUTES nach dem letzten Eingriff unberuehrt.

Umgebung:  SHIFT_MACHINES=<Name>=<Control-URL>,...   SHIFT_PROFILE=realistic|demo   SHIFT_SEED=1   MANUAL_MINUTES=10
Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from plan import TAU, phase_at, temperature_at

log = logging.getLogger("shift-sim")

# Der Simulator haelt eine gesetzte Temperatur 15 s, danach uebernimmt seine Automatik: deutlich oefter setzen
TICK_SECONDS = 5.0
STATE_KEYS = ("device_health", "machinery_item_state", "machinery_operation_mode")
NORMAL = {"device_health": "NORMAL", "machinery_item_state": "Executing", "machinery_operation_mode": "Processing"}


class SimulatorClient:
    def __init__(self, name: str, base_url: str):
        self.url = f"{base_url.rstrip('/')}/opc/machines/{quote(name, safe='')}"

    def _request(self, path: str, payload: dict | None = None) -> dict:
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(f"{self.url}/{path}", data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=3) as response:
            return json.loads(response.read())

    def state(self) -> dict:
        return self._request("state")

    def set(self, values: dict) -> None:
        self._request("set", values)


def observed(state: dict) -> dict:
    return {
        "device_health": state["device_health_name"],
        "machinery_item_state": state["machinery_item_state"],
        "machinery_operation_mode": state["machinery_operation_mode"],
        # Nur eine gehaltene Temperatur kann von Hand gesetzt sein, sonst laeuft die Automatik des Simulators
        "temperature": state["temperature"] if state["auto_temp_paused"] else None,
    }


class MachineShift:
    """Fuehrt eine Maschine durch ihren Plan und tritt zurueck, sobald jemand von Hand eingreift."""

    def __init__(self, name: str, client, profile: str, seed: int, manual_for: timedelta):
        self.name, self.client, self.profile, self.seed, self.manual_for = name, client, profile, seed, manual_for
        self.last_set: dict | None = None      # was hier zuletzt gesetzt wurde; None = noch nichts
        self.last_seen: dict | None = None     # letzter Zustand waehrend eines Handeingriffs
        self.manual_until: datetime | None = None
        self.power_on_hours = 0.0

    def _is_manual(self, state: dict, seen: dict, now: datetime) -> bool:
        restarted = state["power_on_hours"] < self.power_on_hours  # Zaehler beginnt neu: kein Handeingriff
        self.power_on_hours = state["power_on_hours"]
        if restarted:
            log.info("[%s] Simulator neu gestartet, Schicht uebernimmt wieder", self.name)
            self.last_set = self.manual_until = None
            return False

        reference = self.last_seen if self.manual_until else self.last_set
        changed = reference is not None and (
            any(seen[k] != reference[k] for k in STATE_KEYS)
            or (seen["temperature"] is not None and seen["temperature"] != reference["temperature"])
        )
        if changed:
            if not self.manual_until:
                log.info("[%s] Von Hand geaendert, Schicht pausiert", self.name)
            self.manual_until = now + self.manual_for
        self.last_seen = seen
        if self.manual_until and now >= self.manual_until:
            log.info("[%s] Schicht uebernimmt wieder", self.name)
            self.manual_until = self.last_set = None
        return self.manual_until is not None

    def tick(self, now: datetime) -> None:
        state = self.client.state()
        if self._is_manual(state, observed(state), now):
            return
        phase = phase_at(self.profile, self.seed, self.name, now)
        wanted = {**phase.state, "temperature": temperature_at(self.profile, self.seed, self.name, now)}
        if self.last_set is None or any(self.last_set[k] != wanted[k] for k in STATE_KEYS):
            log.info("[%s] %s (%s) bis %s", self.name, phase.kind, phase.health, phase.end.strftime("%H:%M:%S UTC"))
            self.client.set(wanted)
        else:
            self.client.set({"temperature": wanted["temperature"]})
        self.last_set = wanted

    def release(self, now: datetime) -> None:
        """Beim Beenden: Maschine wieder normal laufen lassen, ausser jemand steuert sie gerade von Hand."""
        state = self.client.state()
        if self.last_set is not None and not self._is_manual(state, observed(state), now):
            self.client.set({**NORMAL, "resume_auto_temp": True})


def parse_machines(text: str) -> dict[str, str]:
    machines = dict(part.strip().split("=", 1) for part in text.split(",") if part.strip())
    if not machines:
        raise SystemExit("SHIFT_MACHINES fehlt, z. B. CNC-LATHE-04=http://uretos-machine-lathe-04:8843")
    return machines


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    profile = os.environ.get("SHIFT_PROFILE", "realistic")
    if profile not in TAU:
        raise SystemExit(f"SHIFT_PROFILE '{profile}' unbekannt, erlaubt: {', '.join(TAU)}")
    seed = int(os.environ.get("SHIFT_SEED", "1"))
    manual_for = timedelta(minutes=float(os.environ.get("MANUAL_MINUTES", "10")))
    shifts = [
        MachineShift(name, SimulatorClient(name, url), profile, seed, manual_for)
        for name, url in parse_machines(os.environ.get("SHIFT_MACHINES", "")).items()
    ]
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    def attempt(shift: MachineShift, action: str) -> None:
        try:
            getattr(shift, action)(datetime.now(timezone.utc))
        except Exception as exc:  # Simulator weg oder gerade im Neustart: die anderen laufen weiter
            log.warning("[%s] Simulator nicht erreichbar: %s", shift.name, exc)

    log.info("Schicht '%s' (Seed %d) fuer %s", profile, seed, ", ".join(s.name for s in shifts))
    with ThreadPoolExecutor(max_workers=min(16, len(shifts))) as pool:
        while not stop.is_set():
            list(pool.map(lambda s: attempt(s, "tick"), shifts))
            stop.wait(TICK_SECONDS)
        log.info("Beende, Maschinen laufen normal weiter")
        list(pool.map(lambda s: attempt(s, "release"), shifts))


if __name__ == "__main__":
    main()
