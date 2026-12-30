import os
import sys
import time
import logging
import subprocess
import threading
import math
import requests
from collections import Counter
from dataclasses import dataclass
from typing import Optional
from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
from box_identity import KEY_FILE, auth_headers, mac_addresses, new_key
from opc_inspector import inspect_machines

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("uretos.poller")



# Handler-Filter: unterdrückt alle Records der OPC-UA-Bibliotheken unterhalb von WARNING.
# "opcua" = python-opcua (von opc_inspector.py genutzt), "asyncua" = asyncua (Poller).
class SilenceOpcUaLibs(logging.Filter):
    _PREFIXES = ("opcua", "asyncua")

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.name.startswith(self._PREFIXES) and record.levelno < logging.WARNING)


for _handler in logging.root.handlers:
    _handler.addFilter(SilenceOpcUaLibs())


GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://gateway-api:8080")
HARDWARE_ID = os.environ.get("BOX_HARDWARE_ID") or os.environ.get("HARDWARE_ID")  # ohne ID startet die Box nicht
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL_SECONDS", 10))
HARD_MAX_MACHINES = 5  # Physische Obergrenze der Box

# Automatische Verteilung: Jede Box beansprucht beim Gateway zunächst nur ihren fairen Anteil
# (Maschinen / Anzahl gepairter Boxen im Tenant). Erst nach TAKEOVER_AFTER_SECONDS darf sie über den
# fairen Anteil hinaus freie Maschinen übernehmen (z. B. weil eine andere Box ausgefallen ist).
# Von anderen Boxen belegte Maschinen werden frühestens nach CLAIM_RETRY_SECONDS erneut versucht.
CLAIM_RETRY_SECONDS = int(os.environ.get("CLAIM_RETRY_SECONDS", 60))
TAKEOVER_AFTER_SECONDS = int(os.environ.get("TAKEOVER_AFTER_SECONDS", 120))
# Nach dem Pairing erst kurz warten, bevor Maschinen beansprucht werden, damit gleichzeitig startende Boxen
# sich gegenseitig als gepairt sehen und der faire Anteil für alle gleich berechnet wird.
INITIAL_CLAIM_DELAY_SECONDS = int(os.environ.get("INITIAL_CLAIM_DELAY_SECONDS", 15))


@dataclass
class OwnedMachine:
    """Eine Maschine, die das Gateway dieser Box zugesprochen hat."""

    machine_id: str    # vergibt der Server; darunter laufen Telemetrie und Status
    name: str
    endpoint_url: str
    node_id: Optional[str] = None    # wo der Scan die Maschine gefunden hat; dort liest der Telemetrie-Poller
    node_name: Optional[str] = None  # BrowseName dieses Knotens


class OpcUaMdnsListener(ServiceListener):
    """Sammelt alle im lokalen Netzwerk angekündigten OPC-UA-Endpunkte per mDNS."""

    def __init__(self):
        self._lock = threading.Lock()
        self._endpoints: dict[str, tuple[str, int]] = {}

    def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        info = zc.get_service_info(type_, name)
        if not info or not info.addresses:
            return
        ip = ".".join(str(b) for b in info.addresses[0])
        port = info.port
        with self._lock:
            if name not in self._endpoints:
                log.info("mDNS Service erkannt: %s -> opc.tcp://%s:%d", name, ip, port)
            self._endpoints[name] = (ip, port)

    def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        self.add_service(zc, type_, name)

    def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        with self._lock:
            if name in self._endpoints:
                log.info("mDNS Service entfernt: %s", name)
                del self._endpoints[name]

    def get_endpoints(self) -> list[tuple[str, int]]:
        with self._lock:
            # Deterministische Sortierung für reproduzierbare Auswahl innerhalb des Lizenzlimits.
            # Jeder Endpoint nur einmal: nach einer Umbenennung ist der alte Name per mDNS noch eine Weile bekannt.
            return list(dict.fromkeys(self._endpoints[k] for k in sorted(self._endpoints)))


def pair() -> bool:
    """Stellt die Box in uretOS vor: ID, MAC-Adressen und ihr Schlüssel. Klappt nur beim ersten Mal, siehe box_identity."""
    macs = mac_addresses()
    for _attempt in range(2):
        resp = requests.post(
            f"{GATEWAY_URL}/v1/connector-boxes/pair",
            json={"hardware_id": HARDWARE_ID, "mac_addresses": macs},
            headers=auth_headers(),
            timeout=10,
        )
        if resp.status_code == 200:
            log.info("Pairing erfolgreich, uretOS kennt diese Box jetzt an ihrem Schlüssel.")
            return True
        if resp.status_code != 409:
            break
        log.info("Der bisherige Schlüssel gilt nicht mehr. Die Box legt einen neuen an.")
        new_key()
    log.warning("uretOS nimmt diese Box nicht an (HTTP %s). Im Admin-Panel prüfen: ID %s, eine der MAC-Adressen %s, "
                "oder dort \"Pair again\" erlauben.", resp.status_code, HARDWARE_ID, ", ".join(macs) or "(keine gefunden)")
    return False


def handshake() -> requests.Response:
    return requests.post(f"{GATEWAY_URL}/v1/connector-boxes/handshake", json={}, headers=auth_headers(), timeout=10)


def perform_handshake() -> tuple[bool, int, str, int]:
    """
    Führt Handshake (und beim ersten Start das Pairing) mit der Gateway-API aus.
    Liefert (erfolgreich, erlaubtes_maschinenlimit, lizenz_status, Anzahl gepairter Boxen des Kunden).
    Status "refused": uretOS hat geantwortet und lehnt diese Box ab. Status "unreachable": keine brauchbare Antwort.
    """
    try:
        resp = handshake()
        if resp.status_code == 401 and pair():
            resp = handshake()

        if resp.status_code == 200:
            data = resp.json()
            boxes = max(1, int(data.get("paired_boxes", 1)))
            licensing = data.get("licensing", {})
            raw_limit = int(licensing.get("max_machines", HARD_MAX_MACHINES))
            license_status = licensing.get("status", "active")

            if license_status != "active":
                return True, 0, license_status, boxes

            allowed_limit = max(0, min(raw_limit, HARD_MAX_MACHINES))
            return True, allowed_limit, license_status, boxes

        log.warning("Gateway-Handshake fehlgeschlagen mit Status %s", resp.status_code)
        return False, 0, "refused" if resp.status_code in (401, 403) else "unreachable", 1

    except Exception as exc:
        log.warning("Gateway nicht erreichbar (%s)", exc)
        return False, 0, "unreachable", 1


def stop_all_workers(active_workers: dict[str, subprocess.Popen]) -> None:
    """Beendet alle laufenden Telemetrie-Subprozesse sauber."""
    for m_id, proc in list(active_workers.items()):
        if proc.poll() is None:
            log.info("Stoppe Telemetrie-Poller-Subprozess für Maschine: %s", m_id)
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        del active_workers[m_id]


def stop_excess_workers(active_workers: dict[str, subprocess.Popen], allowed_ids: set[str]) -> None:
    """Beendet die Worker aller Maschinen, deren ID nicht in `allowed_ids` steht."""
    for m_id, proc in list(active_workers.items()):
        if m_id not in allowed_ids:
            if proc.poll() is None:
                log.info("Stoppe nicht mehr benötigten Worker für Maschine: %s", m_id)
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            del active_workers[m_id]


def machines_by_key(machines: list) -> dict:
    """
    Ordnet jeder Maschine einen Schlüssel zu, an dem die Box sie beim nächsten Scan wiedererkennt:
    Hersteller + Seriennummer, damit eine umbenannte Maschine dieselbe bleibt. Ohne Seriennummer, oder wenn
    verschiedene Maschinen dieselbe melden, zählt der Name. Gleiche Seriennummer und gleicher Name ist eine
    Maschine, die über zwei Adressen erreichbar ist. Der Schlüssel gilt nur in der Box, die ID vergibt der Server.
    """
    def serial_key(m) -> Optional[str]:
        return f"serial:{m.manufacturer or ''}|{m.serial}".lower() if m.serial else None

    uses = Counter(key for key, _name in {(serial_key(m), m.name) for m in machines})
    result: dict = {}
    for m in machines:
        key = serial_key(m)
        if key and uses[key] > 1:
            log.warning("Seriennummer %s ist mehrfach vergeben, Maschine %s wird am Namen erkannt.", m.serial, m.name)
            m.serial_unique = False  # auch der Server darf sie nicht zusammenlegen
            key = None
        result[key or f"name:{m.name}"] = m
    return result


def discover_all(endpoints: list[tuple[str, int]]) -> dict:
    """Inspiziert ALLE per mDNS gefundenen Endpoints (ohne Lizenzkappung) und liefert Schlüssel -> Maschine."""
    machines: list = []
    for host, port in endpoints:
        try:
            found = inspect_machines(host, port, max_machines=50)
        except Exception as exc:
            log.warning("Inspektion von %s:%d fehlgeschlagen: %s", host, port, exc)
            continue
        for m in found:
            m.machine_id = m.name  # Vorschlag; verbindlich ist die ID in der Antwort des Gateways
            m.endpoint_url = f"opc.tcp://{host}:{port}"
            machines.append(m)
    return machines_by_key(machines)


def register_machines(machines: list) -> tuple[str, str, list[str]]:
    """
    Registriert Maschinen für diese Box beim Gateway. Liefert (Ergebnis, Detail, IDs vom Server in
    derselben Reihenfolge wie `machines`, nur bei ok). Das Gateway entscheidet verbindlich:
      200                      -> ok     (Maschine gehört dieser Box)
      409 machine_taken        -> taken  (gehört bereits einer anderen Box)
      409 box_limit_reached    -> limit  (Lizenz-/Hardwarelimit dieser Box erreicht)
      machine_ambiguous        -> taken  (Name mehrfach vorhanden, ohne Seriennummer nicht zuzuordnen)
      sonst                    -> error
    """
    try:
        resp = requests.post(
            f"{GATEWAY_URL}/v1/connector-boxes/autoscan",
            json={"machines": [m.to_dict() for m in machines]},
            headers=auth_headers(),
            timeout=15,
        )
    except Exception as exc:
        return "error", str(exc), []

    if resp.status_code == 200:
        try:
            ids = [entry["machine_id"] for entry in resp.json()["machines"]]
        except (ValueError, KeyError, TypeError):
            ids = []
        if len(ids) != len(machines) or not all(ids):
            return "error", "Antwort des Gateways ohne passende Maschinen-IDs", []
        return "ok", "", ids
    if resp.status_code in (400, 409):
        try:
            code = resp.json().get("error_code")
        except ValueError:
            code = None
        if code in ("machine_taken", "machine_ambiguous"):
            return "taken", resp.text, []
        if code == "box_limit_reached":
            return "limit", resp.text, []
    return "error", f"HTTP {resp.status_code}: {resp.text[:200]}", []


def claim_target(total_machines: int, boxes: int, limit: int, uptime_seconds: float) -> int:
    """Wie viele Maschinen diese Box jetzt halten darf: fairer Anteil, nach Karenzzeit das volle Lizenzlimit."""
    fair_share = min(limit, math.ceil(total_machines / max(1, boxes)))
    return limit if uptime_seconds >= TAKEOVER_AFTER_SECONDS else fair_share


def remember(owned: dict[str, OwnedMachine], key: str, machine_id: str, m) -> None:
    """Übernimmt den bestätigten Stand. Eine Maschinen-ID steht nie unter zwei Schlüsseln."""
    for other in [k for k, o in owned.items() if o.machine_id == machine_id and k != key]:
        del owned[other]
    before = owned.get(key)
    if before and (before.machine_id, before.name) != (machine_id, m.name):
        log.info("Maschine %s (ID %s) heißt jetzt %s (ID %s).", before.name, before.machine_id, m.name, machine_id)
    owned[key] = OwnedMachine(machine_id, m.name, m.endpoint_url, m.node_id, m.node_name)


def follow_changed_keys(owned: dict[str, OwnedMachine], discovered: dict) -> None:
    """Der Schlüssel wechselt, wenn eine Seriennummer dazukommt oder wegfällt: dann am Namen wiedererkennen."""
    for key in [k for k in owned if k not in discovered]:
        same_name = [k for k, m in discovered.items() if k not in owned and m.name == owned[key].name]
        # Zwei verschiedene Seriennummern sind zwei Maschinen, auch bei gleichem Namen
        if len(same_name) == 1 and not (key.startswith("serial:") and same_name[0].startswith("serial:")):
            owned[same_name[0]] = owned.pop(key)


def release_replaced_machines(owned: dict[str, OwnedMachine], discovered: dict) -> None:
    """
    Meldet sich an einem Endpoint nur noch eine andere Maschine, ist die alte dort nicht mehr. Ihr Telemetrie-Poller
    muss enden, sonst liefen die Werte der neuen unter der alten ID. Antwortet der Endpoint gar nicht, bleibt sie.
    """
    answering = {m.endpoint_url for m in discovered.values()}
    for key in [k for k, o in owned.items() if k not in discovered and o.endpoint_url in answering]:
        gone = owned.pop(key)
        log.warning("Maschine %s (ID %s) ist an %s nicht mehr vorhanden.", gone.name, gone.machine_id, gone.endpoint_url)


def sync_owned_machines(owned: dict[str, OwnedMachine], discovered: dict) -> None:
    """Meldet die bereits gehaltenen Maschinen erneut (Heartbeat/Update) und gibt verlorene frei."""
    follow_changed_keys(owned, discovered)
    release_replaced_machines(owned, discovered)
    visible = [k for k in sorted(owned) if k in discovered]
    if not visible:
        return
    outcome, detail, ids = register_machines([discovered[k] for k in visible])
    if outcome == "ok":
        for key, machine_id in zip(visible, ids):
            remember(owned, key, machine_id, discovered[key])
        return
    if outcome in ("taken", "limit"):
        # Batch abgelehnt: einzeln prüfen und Maschinen, die inzwischen anderen gehören, verwerfen
        for key in visible:
            m = discovered[key]
            single, detail, ids = register_machines([m])
            if single == "ok":
                remember(owned, key, ids[0], m)
            elif single == "taken":
                log.warning("Maschine %s gehört nicht mehr dieser Box: %s", m.name, detail)
                owned.pop(key, None)
    else:
        log.warning("Synchronisation der eigenen Maschinen fehlgeschlagen: %s", detail)


def claim_new_machines(
    owned: dict[str, OwnedMachine], discovered: dict, target: int, taken_at: dict[str, float], now: float
) -> None:
    """Beansprucht beim Gateway freie Maschinen, bis `target` erreicht ist (das Gateway verhindert Doppelbelegung)."""
    for key, m in sorted(discovered.items(), key=lambda item: (item[1].name, item[0])):
        if len(owned) >= target:
            return
        if key in owned:
            continue
        last = taken_at.get(key)
        if last is not None and now - last < CLAIM_RETRY_SECONDS:
            continue
        outcome, detail, ids = register_machines([m])
        if outcome == "ok":
            remember(owned, key, ids[0], m)
            taken_at.pop(key, None)
            log.info("Maschine %s (ID %s) übernommen (%d/%d).", m.name, ids[0], len(owned), target)
        elif outcome == "taken":
            taken_at[key] = now
        elif outcome == "limit":
            log.info("Boxlimit laut Gateway erreicht, keine weiteren Maschinen.")
            return
        else:
            log.warning("Übernahme von Maschine %s fehlgeschlagen: %s", m.name, detail)
            return


def worker_command(machine: OwnedMachine) -> list[str]:
    command = [
        "python", "telemetry_poller.py",
        "--machine", machine.machine_id,
        "--node-name", machine.node_name or machine.name,
        "--endpoint", machine.endpoint_url,
    ]
    return [*command, "--node-id", machine.node_id] if machine.node_id else command


def run_workers(active_workers: dict[str, subprocess.Popen], machines: list[OwnedMachine]) -> None:
    """Ein Telemetrie-Poller je Maschine. Neu gestartet wird er nach einem Absturz und bei neuem Namen, Knoten oder Endpoint."""
    stop_excess_workers(active_workers, {m.machine_id for m in machines})
    for machine in machines:
        command = worker_command(machine)
        proc = active_workers.get(machine.machine_id)
        if proc is not None and proc.args != command:
            stop_excess_workers(active_workers, set(active_workers) - {machine.machine_id})
            proc = None
        if proc is None or proc.poll() is not None:
            log.info("Starte nativen Telemetrie-Poller-Subprozess für Maschine: %s (ID %s) bei %s",
                     machine.name, machine.machine_id, machine.endpoint_url)
            active_workers[machine.machine_id] = subprocess.Popen(command)


def main() -> None:
    log.info("Initialisiere uretOS Connector-Box Edge Poller...")
    if not HARDWARE_ID:
        log.error("BOX_HARDWARE_ID fehlt: Diese Box braucht ihre eigene ID, so wie sie in uretOS angelegt ist.")
        sys.exit(1)
    log.info("Starte Shopfloor-Poller für Box: %s", HARDWARE_ID)
    try:
        auth_headers()  # legt beim ersten Start den Schlüssel an
    except OSError as exc:
        log.error("Der Schlüssel der Box lässt sich nicht unter %s speichern (%s). Ohne ihn würde uretOS sie nach dem "
                  "nächsten Neustart nicht mehr erkennen.", KEY_FILE, exc)
        sys.exit(1)

    zeroconf = Zeroconf()
    listener = OpcUaMdnsListener()
    browser = ServiceBrowser(zeroconf, "_opcua-tcp._tcp.local.", listener)

    # 1. Initialer Pairing- & Lizenz-Handshake
    log.info("Warte auf Pairing-Handshake für Box: %s", HARDWARE_ID)
    paired = False
    max_licensed_machines = 0
    boxes = 1  # gepairte Boxen des Kunden, diese eingeschlossen

    while not paired:
        ok, limit, status, paired_boxes = perform_handshake()
        if ok:
            paired = True
            max_licensed_machines = limit
            boxes = paired_boxes
            log.info(
                "Handshake abgeschlossen für Box %s (Lizenzstatus: %s, max_machines: %d)",
                HARDWARE_ID,
                status,
                max_licensed_machines,
            )
        else:
            time.sleep(5)

    # 2. Hauptschleife: Lizenz-Sync, mDNS-Inspektion, Maschinen beanspruchen & Subprozess-Verwaltung
    active_workers: dict[str, subprocess.Popen] = {}
    owned: dict[str, OwnedMachine] = {}     # Schlüssel (machines_by_key) -> dieser Box zugesprochene Maschine
    taken_at: dict[str, float] = {}         # Schlüssel -> Zeitpunkt, zu dem die Maschine als "belegt" gemeldet wurde
    last_summary = None
    started_at = time.monotonic()

    try:
        while True:
            try:
                # Periodischer Handshake, damit Lizenzänderungen / Sperrungen (0) im Betrieb greifen
                ok, limit, status, paired_boxes = perform_handshake()
                if ok or status == "refused":
                    if limit != max_licensed_machines:
                        log.info(
                            "Lizenzkontingent aktualisiert: %d -> %d (Status: %s)",
                            max_licensed_machines,
                            limit,
                            status,
                        )
                    max_licensed_machines = limit
                    boxes = paired_boxes

                if max_licensed_machines == 0:
                    log.warning(
                        "Lizenzkontingent für Box %s ist 0 (Status: %s). Stoppe alle aktiven Worker.",
                        HARDWARE_ID,
                        status,
                    )
                    stop_all_workers(active_workers)
                    time.sleep(POLL_INTERVAL)
                    continue

                endpoints = listener.get_endpoints()
                if not endpoints:
                    log.info("Keine OPC-UA mDNS-Services im Netzwerk gefunden.")
                    time.sleep(POLL_INTERVAL)
                    continue

                discovered = discover_all(endpoints)
                if not discovered:
                    log.warning("Keine gültigen OPC-UA Maschinen-Knoten bei der Inspektion gefunden.")
                    time.sleep(POLL_INTERVAL)
                    continue

                now = time.monotonic()
                sync_owned_machines(owned, discovered)

                target = claim_target(len(discovered), boxes, max_licensed_machines, now - started_at)
                if now - started_at >= INITIAL_CLAIM_DELAY_SECONDS:
                    claim_new_machines(owned, discovered, target, taken_at, now)

                # Harte Kappung auf das lizenzierte Kontingent (max. 5)
                active = sorted(owned.values(), key=lambda o: o.machine_id)[:max_licensed_machines]

                summary = (tuple((o.machine_id, o.name) for o in active), target, boxes)
                if summary != last_summary:
                    log.info(
                        "Zuweisung Box %s: %d/%d Maschinen (Ziel %d bei %d Box(en), %d im Netz gefunden): %s",
                        HARDWARE_ID,
                        len(active),
                        max_licensed_machines,
                        target,
                        boxes,
                        len(discovered),
                        ", ".join(o.name for o in active) or "-",
                    )
                    last_summary = summary

                run_workers(active_workers, active)

            except Exception as exc:
                log.error("Fehler in der Polling-/Inspektionsschleife: %s", exc)

            time.sleep(POLL_INTERVAL)
    finally:
        stop_all_workers(active_workers)
        browser.cancel()
        zeroconf.close()


if __name__ == "__main__":
    main()