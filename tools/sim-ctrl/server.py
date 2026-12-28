#!/usr/bin/env python3
"""
sim-control: kleine Test-Oberflaeche, um die OPC-UA-Maschinensimulatoren direkt zu steuern.

Prinzip: Der Zustand wird NICHT ueber die uretOS-API gesetzt, sondern direkt am Simulator
(HTTP-Control-Schnittstelle /opc/state, /opc/set), erreicht per `docker exec` im jeweiligen
Simulator-Container. Dadurch ist weder eine Container-IP noch ein Port-Mapping auf den Host noetig.

Simulator-Server werden automatisch gefunden: alle laufenden Container, deren Name mit
SIMCTL_PREFIX beginnt (Default "uretos-machine-") UND die MACHINE_NAME in ihrer Umgebung
setzen (so werden Dienste wie uretos-machine-command-service ausgeschlossen).
MACHINE_NAME, SERVER_NAME, PORT und CONTROL_PORT werden aus der Container-Umgebung gelesen.

Ein Server kann mehrere Maschinen enthalten (MACHINES=n bzw. MACHINE_NAMES im Simulator). Der Zustand aller
Maschinen eines Servers kommt mit einem Aufruf (GET /opc/machines); aeltere Simulatoren ohne diesen Pfad
werden als Server mit einer Maschine behandelt (GET /opc/state).

API:  GET  /api/machines                                       alle Maschinen (flach, mit server_name/container)
      POST /api/servers/<Container>/machines/<Name>/set        eindeutig, auch bei gleichen Namen auf mehreren Servern
      POST /api/machines/<Name>/set                            nur wenn der Name genau einmal vorkommt (sonst 409)
      POST /api/servers/<Container>/machines/<Name>/shift      virtuelle Schicht: {"mode": "shift"|"manual"} oder {"fault": true|false}

Laeuft die virtuelle Schicht (tools/shift-sim), liefert /api/machines je Maschine zusaetzlich "shift" (Modus, Phase).

Nur Python-Standardbibliothek. Start:  python server.py   ->  http://127.0.0.1:8099
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

HOST = os.environ.get("SIMCTL_HOST", "127.0.0.1")
PORT = int(os.environ.get("SIMCTL_PORT", "8099"))
CONTAINER_PREFIX = os.environ.get("SIMCTL_PREFIX", "uretos-machine-")
# Virtuelle Schicht (tools/shift-sim): "control_port" ist nur in ihrem Container erreichbar
SHIFT = {"container": os.environ.get("SIMCTL_SHIFT", "uretos-shift-sim"), "control_port": 8850}
DISCOVERY_TTL_SEC = 5.0
DOCKER_TIMEOUT_SEC = 6.0
INDEX_FILE = Path(__file__).with_name("index.html")


# ---------------------------------------------------------------- Docker-Zugriff

class DockerError(RuntimeError):
    pass


def run_docker(args: list[str], timeout: float = DOCKER_TIMEOUT_SEC) -> str:
    try:
        res = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise DockerError("docker CLI nicht gefunden") from exc
    except subprocess.TimeoutExpired as exc:
        raise DockerError(f"docker {args[0]}: Timeout nach {timeout:.0f}s") from exc
    if res.returncode != 0:
        lines = (res.stderr or res.stdout).strip().splitlines()
        raise DockerError(lines[-1] if lines else f"docker {args[0]}: exit {res.returncode}")
    return res.stdout


# ---------------------------------------------------------------- Maschinen-Discovery

_discovery_lock = threading.Lock()
_discovery_cache: tuple[float, list[dict]] | None = None


def discover_servers() -> list[dict]:
    """Findet laufende Simulator-Container (= OPC-Server) und liest Name/Ports aus deren Umgebung."""
    out = run_docker(["ps", "--filter", f"name={CONTAINER_PREFIX}", "--format", "{{.Names}}"])
    names = sorted(n.strip() for n in out.splitlines() if n.strip().startswith(CONTAINER_PREFIX))
    if not names:
        return []

    servers: list[dict] = []
    for item in json.loads(run_docker(["inspect", *names])):
        container = (item.get("Name") or "").lstrip("/")
        env = dict(e.split("=", 1) for e in (item.get("Config", {}).get("Env") or []) if "=" in e)
        # Der Namens-Prefix allein reicht nicht (z.B. uretos-machine-command-service):
        # nur Container mit MACHINE_NAME in der Umgebung sind Simulatoren.
        if "MACHINE_NAME" not in env:
            continue
        try:
            opc_port = int(env.get("PORT", "4840"))
            control_port = int(env.get("CONTROL_PORT", str(opc_port + 4000)))
            multi = bool(env.get("MACHINE_NAMES")) or int(env.get("MACHINES") or 1) > 1
        except ValueError:
            continue
        servers.append(
            {
                "container": container,
                "server_name": env.get("SERVER_NAME") or env["MACHINE_NAME"],
                "base_name": env["MACHINE_NAME"],
                "multi": multi,
                "opc_port": opc_port,
                "control_port": control_port,
            }
        )
    return sorted(servers, key=lambda s: (s["server_name"], s["container"]))


def get_servers(force: bool = False) -> list[dict]:
    global _discovery_cache
    with _discovery_lock:
        now = time.monotonic()
        if not force and _discovery_cache and now - _discovery_cache[0] < DISCOVERY_TTL_SEC:
            return _discovery_cache[1]
        servers = discover_servers()
        _discovery_cache = (now, servers)
        return servers


def find_server(container: str) -> dict | None:
    for force in (False, True):  # zweiter Versuch mit frischer Discovery
        for s in get_servers(force=force):
            if s["container"] == container:
                return s
    return None


# ---------------------------------------------------------------- Zugriff auf die Sim-Control-API

# Laeuft im Simulator-Container (dort ist Python vorhanden). Parameter kommen per argv,
# nichts wird in den Code interpoliert.
_CONTROL_SCRIPT = """
import sys, json, urllib.request, urllib.error
method, url, body = sys.argv[1], sys.argv[2], sys.argv[3]
data = body.encode() if body else None
headers = {"Content-Type": "application/json"} if data else {}
req = urllib.request.Request(url, data=data, method=method, headers=headers)
try:
    with urllib.request.urlopen(req, timeout=3) as r:
        print(json.dumps({"code": r.status, "body": r.read().decode()}))
except urllib.error.HTTPError as e:
    print(json.dumps({"code": e.code, "body": e.read().decode()}))
"""


def control_request(machine: dict, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    """HTTP-Aufruf gegen die Control-Schnittstelle eines Simulators via docker exec."""
    url = f"http://127.0.0.1:{machine['control_port']}{path}"
    body = json.dumps(payload) if payload is not None else ""
    out = run_docker(
        ["exec", machine["container"], "python", "-c", _CONTROL_SCRIPT, method, url, body]
    )
    wrapper = json.loads(out)
    return int(wrapper["code"]), (json.loads(wrapper["body"]) if wrapper["body"] else {})


def query_server(server: dict) -> list[dict]:
    """Zustand aller Maschinen eines Servers: bevorzugt GET /opc/machines (ein Aufruf), sonst (aelterer Simulator) GET /opc/state."""
    base = {
        "container": server["container"],
        "server_name": server["server_name"],
        "opc_port": server["opc_port"],
        "control_port": server["control_port"],
    }
    error = None
    try:
        code, data = control_request(server, "GET", "/opc/machines")
        if code == 200 and isinstance(data.get("machines"), list):
            states = data["machines"]
            return [
                dict(base, machine_name=s["machine_name"], server_machine_count=len(states), state=s, error=None)
                for s in states
            ]
        if code == 404:  # aelterer Simulator: genau eine Maschine
            code, data = control_request(server, "GET", "/opc/state")
            if code == 200:
                return [dict(base, machine_name=data["machine_name"], server_machine_count=1, state=data, error=None)]
        error = f"Simulator antwortet mit HTTP {code}"
    except (DockerError, ValueError, KeyError) as exc:
        error = str(exc)
    # Server nicht erreichbar: ein Platzhalter (die Maschinennamen sind dann unbekannt)
    placeholder = server["server_name"] if server["multi"] else server["base_name"]
    return [dict(base, machine_name=placeholder, server_machine_count=1, state=None, error=error)]


def query_shift() -> dict:
    """status: running, off (Container laeuft nicht) oder unreachable; machines nach (Simulator-Container, Name)."""
    try:
        code, data = control_request(SHIFT, "GET", "/shift")
        if code == 200:
            return {"status": "running", "profile": data["profile"],
                    "machines": {(m["simulator"], m["name"]): m for m in data["machines"]}}
        error = f"Schicht antwortet mit HTTP {code}"
    except (DockerError, ValueError, KeyError) as exc:
        error = str(exc)
    off = "No such container" in error or "is not running" in error
    return {"status": "off" if off else "unreachable", "profile": None, "machines": {}}


def collect_all() -> dict:
    """Maschinen und virtuelle Schicht in einer Antwort (parallel abgefragt)."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(query_shift)
        machines = collect_machines()
        shift = pending.result()
    by_machine = shift.pop("machines")
    return {"machines": [dict(m, shift=by_machine.get((m["container"], m["machine_name"]))) for m in machines], "shift": shift}


def collect_machines() -> list[dict]:
    """Alle Maschinen aller Server inkl. aktuellem Zustand (Server parallel abgefragt)."""
    servers = get_servers()
    if not servers:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(servers))) as pool:
        groups = list(pool.map(query_server, servers))
    return sorted((e for g in groups for e in g), key=lambda e: (e["server_name"], e["machine_name"]))


# ---------------------------------------------------------------- Status setzen

# Nur diese Felder duerfen ueber die Oberflaeche gesetzt werden.
ALLOWED_SET_KEYS = ("status", "device_health", "temperature", "resume_auto_temp", "machinery_item_state", "machinery_operation_mode")
TEMP_MIN_C, TEMP_MAX_C = -50.0, 400.0


def sim_machine_request(server: dict, name: str, action: str, payload: dict | None = None) -> tuple[int, dict]:
    """action: 'state' oder 'set'. Neuer Simulator: /opc/machines/<Name>/<action>. Aelterer Simulator (nur eine
    Maschine): /opc/state bzw. /opc/set, aber nur, wenn der Maschinenname stimmt."""
    method = "GET" if action == "state" else "POST"
    code, body = control_request(server, method, f"/opc/machines/{quote(name, safe='')}/{action}", payload)
    if code == 404 and body.get("error") == "not found":
        code0, st = control_request(server, "GET", "/opc/state")
        if code0 != 200 or st.get("machine_name") != name:
            return 404, {"error": "unknown machine"}
        return control_request(server, method, f"/opc/{action}", payload)
    return code, body


def set_machine(container: str | None, machine_name: str, payload) -> tuple[int, dict]:
    """Setzt Werte direkt am Simulator. Wertepruefung macht der Simulator (HTTP 400 wird durchgereicht).
    container=None: Maschine nur ueber den Namen suchen (409, wenn der Name auf mehreren Servern vorkommt)."""
    if not isinstance(payload, dict) or not payload:
        return 400, {"ok": False, "error": "Body muss ein nicht-leeres JSON-Objekt sein", "allowed": list(ALLOWED_SET_KEYS)}
    unknown = sorted(set(payload) - set(ALLOWED_SET_KEYS))
    if unknown:
        return 400, {"ok": False, "error": f"Nicht erlaubte Felder: {unknown}", "allowed": list(ALLOWED_SET_KEYS)}
    if any(v is None or v == "" for v in payload.values()):
        return 400, {"ok": False, "error": "Leere Werte sind nicht erlaubt", "allowed": list(ALLOWED_SET_KEYS)}
    if "temperature" in payload:
        t = payload["temperature"]
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
            return 400, {"ok": False, "error": "temperature muss eine endliche Zahl sein"}
        if not TEMP_MIN_C <= t <= TEMP_MAX_C:
            return 400, {"ok": False, "error": f"temperature muss zwischen {TEMP_MIN_C:.0f} und {TEMP_MAX_C:.0f} °C liegen"}
    if "resume_auto_temp" in payload and payload["resume_auto_temp"] is not True:
        return 400, {"ok": False, "error": "resume_auto_temp darf nur true sein"}

    try:
        if container is None:  # Altpfad: eindeutig nur, wenn der Name genau einmal vorkommt
            matches = [e for e in collect_machines() if e["machine_name"] == machine_name and e["state"]]
            if len(matches) > 1:
                return 409, {
                    "ok": False,
                    "error": f"Maschinenname '{machine_name}' kommt auf mehreren Servern vor, bitte Server angeben",
                    "containers": sorted(e["container"] for e in matches),
                }
            if not matches:
                return 404, {"ok": False, "error": f"Unbekannte Maschine: {machine_name}"}
            container = matches[0]["container"]
        server = find_server(container)
    except DockerError as exc:
        return 503, {"ok": False, "error": str(exc)}
    if server is None:
        return 404, {"ok": False, "error": f"Unbekannter Server: {container}"}

    try:
        code, sim = sim_machine_request(server, machine_name, "set", payload)
        if code == 404:
            return 404, {"ok": False, "error": f"Unbekannte Maschine '{machine_name}' auf Server {container}"}
        if code != 200:
            return code, {"ok": False, "machine": machine_name, "container": container,
                          "error": sim.get("error", f"Simulator: HTTP {code}")}
        _, state = sim_machine_request(server, machine_name, "state")
    except (DockerError, ValueError, KeyError) as exc:
        return 502, {"ok": False, "machine": machine_name, "container": container, "error": str(exc)}
    return 200, {"ok": True, "machine": machine_name, "container": container, "updated": sim.get("updated", {}), "state": state}


def set_shift(container: str, machine_name: str, payload) -> tuple[int, dict]:
    """Schaltet eine Maschine der virtuellen Schicht. Wertepruefung macht die Schicht."""
    try:
        server = find_server(container)
        if server is None:
            return 404, {"ok": False, "error": f"Unbekannter Server: {container}"}
        listed = query_shift()["machines"]
        if (container, machine_name) not in listed:
            return 404, {"ok": False, "error": "Schicht läuft nicht oder steuert diese Maschine nicht"}
        code, shift = control_request(SHIFT, "POST", f"/shift/machines/{quote(machine_name, safe='')}/set", payload)
        if code != 200:
            return code, {"ok": False, "error": shift.get("error", f"Schicht: HTTP {code}")}
        code, state = sim_machine_request(server, machine_name, "state")
        if code != 200:
            return 502, {"ok": False, "error": f"Simulator: HTTP {code}"}
    except (DockerError, ValueError, KeyError) as exc:
        return 502, {"ok": False, "error": str(exc)}
    return 200, {"ok": True, "machine": machine_name, "container": container, "shift": shift, "state": state}


# ---------------------------------------------------------------- HTTP-Server

class Handler(BaseHTTPRequestHandler):
    def _json(self, code: int, body: dict) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        path = urlparse(self.path).path

        if path in ("/", "/index.html"):
            if not INDEX_FILE.exists():
                self._json(404, {"ok": False, "error": "index.html fehlt (kommt in einem spaeteren Schritt)"})
                return
            content = INDEX_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return

        if path == "/api/machines":
            try:
                self._json(200, {"ok": True, **collect_all()})
            except DockerError as exc:
                self._json(503, {"ok": False, "error": str(exc)})
            return

        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        parts = [unquote(p) for p in urlparse(self.path).path.strip("/").split("/")]
        if len(parts) == 6 and parts[:2] == ["api", "servers"] and parts[3] == "machines" and parts[5] in ("set", "shift"):
            container, name = parts[2], parts[4]
        elif len(parts) == 4 and parts[:2] == ["api", "machines"] and parts[3] == "set":
            container, name = None, parts[2]
        else:
            self._json(404, {"ok": False, "error": "not found"})
            return

        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 4096:
            self._json(413, {"ok": False, "error": "Body zu gross"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except ValueError as exc:
            self._json(400, {"ok": False, "error": f"Ungueltiges JSON: {exc}"})
            return

        code, body = set_shift(container, name, payload) if parts[-1] == "shift" else set_machine(container, name, payload)
        self._json(code, body)

    def log_message(self, fmt: str, *args) -> None:
        return


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"sim-control laeuft auf http://{HOST}:{PORT}  (Container-Prefix: {CONTAINER_PREFIX})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
