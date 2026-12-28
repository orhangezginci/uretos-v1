"""
shift-sim: laesst simulierte Maschinen von selbst durch einen Arbeitstag laufen (nur fuer Entwicklung und Demo).

Steuert ausschliesslich die Control-Schnittstelle der OPC-UA-Simulatoren (/opc/machines/<Name>/state|set); echte
Maschinen haben sie nicht. Was wann passiert, steht in plan.py.

Handeingriffe (z. B. ueber tools/sim-ctrl) haben Vorrang: weicht der Zustand von dem ab, was hier zuletzt gesetzt
wurde, bleibt die Maschine MANUAL_MINUTES nach dem letzten Eingriff unberuehrt.

Fernbedienung fuer tools/sim-ctrl, nur innerhalb des Containers erreichbar (docker exec), Port CONTROL_PORT:
  GET  /shift                       Profil und je Maschine Modus und aktuelle Phase
  POST /shift/machines/<Name>/set   {"mode": "shift"|"manual"} oder {"fault": true|false}
"manual" gilt bis zum Zurueckschalten oder bis dieses Programm neu startet.

Umgebung:  SHIFT_MACHINES=<Name>=<Control-URL>,...   SHIFT_PROFILE=realistic|demo   SHIFT_SEED=1   MANUAL_MINUTES=10
Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import json
import logging
import math
import os
import signal
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit

from plan import KINDS, TAU, Phase, phase_at, temperature_at

log = logging.getLogger("shift-sim")

# Der Simulator haelt eine gesetzte Temperatur 15 s, danach uebernimmt seine Automatik: deutlich oefter setzen
TICK_SECONDS = 5.0
CONTROL_PORT = 8850
# Dauer einer auf Knopfdruck ausgeloesten Stoerung
FAULT_FOR = {"realistic": timedelta(minutes=10), "demo": timedelta(seconds=90)}
STATE_KEYS = ("device_health", "machinery_item_state", "machinery_operation_mode")
NORMAL = {"device_health": "NORMAL", "machinery_item_state": "Executing", "machinery_operation_mode": "Processing"}


class SimulatorClient:
    def __init__(self, name: str, base_url: str):
        self.host = urlsplit(base_url).hostname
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
        self.manual = False                    # dauerhaft auf "manuell" gestellt
        self.forced: Phase | None = None       # Stoerung auf Knopfdruck, geht dem Plan vor
        self.temperature: float | None = None  # laufender Wert waehrend dieser Stoerung
        self.temp_offset = 0.0                 # Abstand zum Plan danach, klingt ab
        self.last_tick: datetime | None = None
        self.reachable = True
        self.lock = threading.Lock()           # Takt und Fernbedienung laufen in verschiedenen Threads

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
            self.forced = None
        self.last_seen = seen
        if self.manual_until and now >= self.manual_until:
            log.info("[%s] Schicht uebernimmt wieder", self.name)
            self.manual_until = self.last_set = None
        return self.manual_until is not None

    def _phase(self, now: datetime) -> Phase:
        if self.forced and now < self.forced.end:
            return self.forced
        return phase_at(self.profile, self.seed, self.name, now)

    def _temperature(self, now: datetime, current: float) -> float:
        """Temperatur nach Plan; bei einer Stoerung auf Knopfdruck kuehlt die Maschine ab und findet danach zurueck."""
        planned = temperature_at(self.profile, self.seed, self.name, now)
        elapsed = (now - self.last_tick).total_seconds() if self.last_tick else 0.0
        decay = math.exp(-elapsed / TAU[self.profile])
        self.last_tick = now
        if self.forced:
            target = KINDS["fault"][3]
            start = current if self.temperature is None else self.temperature
            self.temperature = target + (start - target) * decay
            self.temp_offset = self.temperature - planned
        else:
            self.temperature = None
            self.temp_offset *= decay
        return round(planned + self.temp_offset, 1)

    def tick(self, now: datetime) -> None:
        with self.lock:
            self._tick(now)

    def _tick(self, now: datetime) -> None:
        if self.forced and now >= self.forced.end:
            self.forced = None
        if self.manual:
            return
        state = self.client.state()
        if self._is_manual(state, observed(state), now):
            return
        phase = self._phase(now)
        wanted = {**phase.state, "temperature": self._temperature(now, state["temperature"])}
        if self.last_set is None or any(self.last_set[k] != wanted[k] for k in STATE_KEYS):
            log.info("[%s] %s (%s) bis %s", self.name, phase.kind, phase.health, phase.end.strftime("%H:%M:%S UTC"))
            self.client.set(wanted)
        else:
            self.client.set({"temperature": wanted["temperature"]})
        self.last_set = wanted

    def release(self, now: datetime) -> None:
        """Beim Beenden: Maschine wieder normal laufen lassen, ausser jemand steuert sie gerade von Hand."""
        with self.lock:
            if self.manual or self.last_set is None:
                return
            state = self.client.state()
            if not self._is_manual(state, observed(state), now):
                self.client.set({**NORMAL, "resume_auto_temp": True})

    def command(self, payload, now: datetime) -> None:
        """Fernbedienung; wirkt mit dem naechsten Takt. ValueError bei unbekannten oder unpassenden Befehlen."""
        with self.lock:
            if payload in ({"mode": "shift"}, {"mode": "manual"}):
                self.manual = payload["mode"] == "manual"
                self.forced = None
            elif isinstance(payload, dict) and payload.keys() == {"fault"} and isinstance(payload["fault"], bool):
                if self.manual:
                    raise ValueError("Maschine steht auf manuell")
                self.forced = None
                if payload["fault"]:
                    self.forced = Phase(now, now + FAULT_FOR[self.profile], "fault", KINDS["fault"][0])
                    self.temperature = None
            else:
                raise ValueError('erlaubt: {"mode": "shift"|"manual"} oder {"fault": true|false}')
            self.manual_until = self.last_set = None  # ein Befehl beendet auch die Pause nach einem Handeingriff
            log.info("[%s] Fernbedienung: %s", self.name, payload)

    def snapshot(self, now: datetime) -> dict:
        """Modus "paused" = nach einem Handeingriff, bis "until" uebernimmt die Schicht wieder."""
        result = {"name": self.name, "simulator": self.client.host, "reachable": self.reachable,
                  "phase": None, "until": None, "forced": False}
        manual_until, forced = self.manual_until, self.forced
        if self.manual:
            return {**result, "mode": "manual"}
        if manual_until:
            return {**result, "mode": "paused", "until": manual_until.isoformat()}
        phase = self._phase(now)
        return {**result, "mode": "shift", "phase": phase.kind, "until": phase.end.isoformat(), "forced": phase is forced}


def attempt(shift: MachineShift, action: str) -> None:
    try:
        getattr(shift, action)(datetime.now(timezone.utc))
        shift.reachable = True
    except Exception as exc:  # Simulator weg oder gerade im Neustart: die anderen laufen weiter
        shift.reachable = False
        log.warning("[%s] Simulator nicht erreichbar: %s", shift.name, exc)


def control_server(profile: str, shifts: list[MachineShift], port: int = CONTROL_PORT) -> ThreadingHTTPServer:
    by_name = {s.name: s for s in shifts}

    class Handler(BaseHTTPRequestHandler):
        def _json(self, code: int, body: dict) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path != "/shift":
                return self._json(404, {"error": "not found"})
            now = datetime.now(timezone.utc)
            self._json(200, {"profile": profile, "machines": [s.snapshot(now) for s in shifts]})

        def do_POST(self) -> None:
            parts = [unquote(p) for p in self.path.strip("/").split("/")]
            if len(parts) != 4 or parts[:2] != ["shift", "machines"] or parts[3] != "set":
                return self._json(404, {"error": "not found"})
            shift = by_name.get(parts[2])
            if shift is None:
                return self._json(404, {"error": "unknown machine"})
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                shift.command(payload, datetime.now(timezone.utc))
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            attempt(shift, "tick")  # sofort umsetzen, nicht erst beim naechsten Takt
            self._json(200, shift.snapshot(datetime.now(timezone.utc)))

        def log_message(self, *_) -> None:
            return

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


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

    threading.Thread(target=control_server(profile, shifts).serve_forever, daemon=True).start()
    log.info("Schicht '%s' (Seed %d) fuer %s", profile, seed, ", ".join(s.name for s in shifts))
    with ThreadPoolExecutor(max_workers=min(16, len(shifts))) as pool:
        while not stop.is_set():
            list(pool.map(lambda s: attempt(s, "tick"), shifts))
            stop.wait(TICK_SECONDS)
        log.info("Beende, Maschinen laufen normal weiter")
        list(pool.map(lambda s: attempt(s, "release"), shifts))


if __name__ == "__main__":
    main()
