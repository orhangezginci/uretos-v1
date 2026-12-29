#!/usr/bin/env python3
import argparse
import asyncio
import logging
import math
import os
import re
import time
from collections import deque

import requests
from asyncua import Client, ua

# 1. Grundlegendes Logging konfigurieren
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("telemetry-poller")
log.setLevel(logging.INFO)


# 2. Handler-Filter: unterdrückt alle asyncua-Records unterhalb von WARNING,
#    unabhängig davon, wann der jeweilige Sub-Logger erzeugt wurde.
class SilenceAsyncua(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.name.startswith("asyncua") and record.levelno < logging.WARNING)


for _handler in logging.root.handlers:
    _handler.addFilter(SilenceAsyncua())

_raw_gateway = os.environ.get("GATEWAY_URL", "http://gateway-api:8080").rstrip("/")
if _raw_gateway.endswith("/v1/telemetry"):
    BASE_GATEWAY_URL = _raw_gateway.removesuffix("/v1/telemetry")
elif _raw_gateway.endswith("/v1"):
    BASE_GATEWAY_URL = _raw_gateway.removesuffix("/v1")
else:
    BASE_GATEWAY_URL = _raw_gateway

TELEMETRY_URL = f"{BASE_GATEWAY_URL}/v1/telemetry"
BOX_HARDWARE_ID = os.environ.get("BOX_HARDWARE_ID") or os.environ.get("HARDWARE_ID")
POLL_INTERVAL = float(os.environ.get("POLL_INTERVAL", "3.0"))

# Standardnahe BrowseNames (case-insensitive), gesucht ausschliesslich unterhalb des Maschinenknotens.
# Bewusst KEIN generisches "State": das wuerde z.B. Server/ServerStatus/State oder
# MachineryItemState/CurrentState faelschlich als Geraetestatus treffen.
TEMP_NODE_NAMES = ["Temperature", "Temp", "CNC_Temperature"]
HEALTH_NODE_NAMES = ["DeviceHealth"]  # OPC 10000-100 (DI), hat Vorrang
STATUS_FALLBACK_NAMES = ["MachineStatus", "Status"]  # nur fuer Maschinen ohne DeviceHealth
PARTS_NODE_NAMES = ["PartsProducedInLifetime", "PartCount", "ProducedParts"]
SPINDLE_ROTATING_NAMES = ["IsRotating"]
OPERATION_DURATION_NAMES = ["OperationDuration"]
POWER_ON_DURATION_NAMES = ["PowerOnDuration"]
# Zustandsmaschinen (OPC 40001-1): gesucht wird das OBJEKT, der Wert steht in dessen Kind "CurrentState".
# ("OperationMode" aus OPC 40501-1 ist etwas anderes: ein Enum-Wert, kein MachineryOperationMode.)
MACHINERY_ITEM_STATE_NAMES = ["MachineryItemState"]
MACHINERY_OPERATION_MODE_NAMES = ["MachineryOperationMode"]
MAX_SEARCH_DEPTH = 4


def bootstrap_configuration() -> tuple[str, str]:
    """
    Führt beim Start einen Zero-Touch-Handshake mit dem Gateway durch,
    um die zugewiesene Tenant-ID und Box-ID dynamisch zu ermitteln.
    """
    handshake_url = f"{BASE_GATEWAY_URL}/v1/connector-boxes/handshake"

    log.info(
        "Starting runtime bootstrap (Handshake) with gateway at %s for hardware_id=%s...",
        handshake_url,
        BOX_HARDWARE_ID,
    )

    while True:
        try:
            response = requests.post(handshake_url, json={"hardware_id": BOX_HARDWARE_ID}, timeout=3)
            if response.status_code == 200:
                data = response.json()
                tenant_id = data.get("tenant_id")
                box_id = data.get("box_id")
                log.info("Bootstrap successful! Assigned Tenant: %s, Box-ID: %s", tenant_id, box_id)
                return tenant_id, box_id
            log.warning(
                "Handshake pending or rejected (%s: %s). Retrying in 5s...",
                response.status_code,
                response.text,
            )
        except Exception as exc:
            log.warning("Gateway not reachable during bootstrap (%s). Retrying in 5s...", exc)

        time.sleep(5)


# Antworten, die "Verbindung oder Sitzung weg" bedeuten, nicht "diesen Wert gibt es nicht"
_CONNECTION_STATUS = {
    getattr(ua.StatusCodes, name) for name in (
        "BadTimeout", "BadRequestTimeout", "BadCommunicationError", "BadConnectionClosed", "BadNotConnected",
        "BadServerNotConnected", "BadServerHalted", "BadShutdown", "BadSessionIdInvalid", "BadSessionClosed",
        "BadSessionNotActivated", "BadSecureChannelClosed", "BadSecureChannelIdInvalid",
        "BadTcpServerTooBusy", "BadTooManySessions", "BadOutOfMemory", "BadResourceUnavailable",
    ) if hasattr(ua.StatusCodes, name)
}


def _raise_if_interrupted(exc: ua.UaStatusCodeError) -> None:
    """Fehlende Werte sind erlaubt. Eine unterbrochene Verbindung darf aber nie wie ein fehlender Wert aussehen."""
    if exc.code in _CONNECTION_STATUS:
        raise exc


async def _browse_children(node) -> list[tuple[int, str, ua.NodeClass, object]]:
    """
    Liefert (ns_index, browse_name, node_class, child) fuer alle Kinder von `node`.
    Knoten mit NodeId-Namespace 0 (OPC-UA-Basis/Server, z.B. ServerStatus) werden konsequent ausgefiltert.
    """
    result = []
    for child in await node.get_children():
        if child.nodeid.NamespaceIndex == 0:
            continue
        try:
            browse_name = await child.read_browse_name()
            node_class = await child.read_node_class()
        except ua.UaStatusCodeError as exc:
            _raise_if_interrupted(exc)
            continue
        result.append((browse_name.NamespaceIndex, browse_name.Name or "", node_class, child))
    return result


async def find_deviceset(client):
    """Findet Objects/DeviceSet (OPC 10000-100) ohne auf einen Namespace-Index festgenagelt zu sein."""
    for _ns, name, node_class, child in await _browse_children(client.nodes.objects):
        if name == "DeviceSet" and node_class == ua.NodeClass.Object:
            return child
    return None


async def find_machine_nodes(client, node_id: str | None, node_name: str) -> list:
    """
    Knoten, unter denen die Werte der Maschine gesucht werden, der wichtigste zuerst:
      1) der Knoten, an dem der Scan sie gefunden hat, solange er noch so heisst,
      2) der gleichnamige Knoten unter Objects/DeviceSet, falls der Server die Maschine zusaetzlich dort fuehrt.
    Nie eine andere Maschine: lieber keine Werte als fremde.
    """
    nodes = []
    if node_id:
        node = client.get_node(node_id)
        try:
            found_name = (await node.read_browse_name()).Name
        except ua.UaStatusCodeError as exc:
            _raise_if_interrupted(exc)
            found_name = None
        if found_name == node_name:
            nodes.append(node)

    deviceset = await find_deviceset(client)
    if deviceset is not None:
        wanted = node_name.strip().lower()
        for _ns, name, node_class, node in await _browse_children(deviceset):
            if node_class == ua.NodeClass.Object and name.lower() == wanted and node not in nodes:
                nodes.append(node)
                break
    return nodes


async def first_hit(find, roots: list, names: list[str]):
    """Sucht mit `find` unter jedem Knoten in `roots`, der erste Treffer zaehlt."""
    for root in roots:
        if hit := await find(root, names):
            return hit
    return None


async def read_optional(hit, convert):
    """Liest einen gefundenen Wert. None, wenn es ihn nicht gibt oder er gerade nicht lesbar ist."""
    if hit is None:
        return None
    try:
        raw = _unwrap(await hit[0].read_value())
    except ua.UaStatusCodeError as exc:
        _raise_if_interrupted(exc)
        if exc.code == ua.StatusCodes.BadNodeIdUnknown:
            raise  # der Server hat seine Knoten neu aufgebaut: neu verbinden und neu suchen
        return None
    try:
        return None if raw is None else convert(raw)
    except (TypeError, ValueError):
        return None


def _number(raw) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"not a number: {raw}")
    return value


def _hours(raw) -> float:
    return round(_number(raw) / 3_600_000.0, 2)


async def find_variable_in_subtree(root, names: list[str], max_depth: int = MAX_SEARCH_DEPTH):
    """
    Breitensuche unterhalb von `root` nach einer Variable mit einem der BrowseNames.
    Prioritaet folgt der Reihenfolge in `names`; innerhalb eines Namens gewinnt der flachste Treffer.
    Rueckgabe: (node, relativer_pfad) oder None.
    """
    wanted = [n.lower() for n in names]
    found: dict[str, tuple[object, str]] = {}
    queue = deque([(root, 0, "")])

    while queue:
        node, depth, path = queue.popleft()
        if depth >= max_depth:
            continue
        try:
            children = await _browse_children(node)
        except ua.UaStatusCodeError as exc:
            _raise_if_interrupted(exc)
            continue
        for _ns, name, node_class, child in children:
            child_path = f"{path}/{name}"
            lname = name.lower()
            if node_class == ua.NodeClass.Variable:
                if lname in wanted and lname not in found:
                    found[lname] = (child, child_path)
            elif node_class == ua.NodeClass.Object:
                queue.append((child, depth + 1, child_path))

    for lname in wanted:
        if lname in found:
            return found[lname]
    return None


async def find_state_machine_value(root, object_names: list[str], max_depth: int = MAX_SEARCH_DEPTH):
    """
    Findet eine Zustandsmaschine (z. B. MachineryItemState, MachineryOperationMode) und liefert deren Wert.
    Das OBJEKT wird ueber seinen BrowseName gesucht, der Wert steht in seinem Kind `CurrentState`. So gibt es
    keine Verwechslung zwischen mehreren Zustandsmaschinen, die alle `CurrentState` heissen, und das Ergebnis
    haengt nicht von der Reihenfolge ab, in der ein Server seine Knoten liefert.
    Fallback fuer vereinfachte Server: eine Variable mit dem Namen der Zustandsmaschine.
    Prioritaet folgt `object_names`, innerhalb eines Namens gewinnt der flachste Treffer.
    Rueckgabe: (node, relativer_pfad) oder None.
    """
    wanted = [n.lower() for n in object_names]
    objects_found: dict[str, tuple[object, str]] = {}
    variables_found: dict[str, tuple[object, str]] = {}
    queue = deque([(root, 0, "")])

    while queue:
        node, depth, path = queue.popleft()
        if depth >= max_depth:
            continue
        try:
            children = await _browse_children(node)
        except ua.UaStatusCodeError as exc:
            _raise_if_interrupted(exc)
            continue
        for _ns, name, node_class, child in children:
            child_path = f"{path}/{name}"
            lname = name.lower()
            if node_class == ua.NodeClass.Object:
                if lname in wanted and lname not in objects_found:
                    objects_found[lname] = (child, child_path)
                queue.append((child, depth + 1, child_path))
            elif node_class == ua.NodeClass.Variable and lname in wanted and lname not in variables_found:
                variables_found[lname] = (child, child_path)

    for lname in wanted:
        if lname in objects_found:
            obj, path = objects_found[lname]
            try:
                for _ns, name, node_class, child in await _browse_children(obj):
                    if node_class == ua.NodeClass.Variable and name.lower() == "currentstate":
                        return child, f"{path}/{name}"
            except ua.UaStatusCodeError as exc:
                _raise_if_interrupted(exc)
        if lname in variables_found:
            return variables_found[lname]
    return None


# OPC 10000-100 (DI): DeviceHealthEnumeration -> (status, error_code)
DEVICE_HEALTH_MAP: dict[int, tuple[str, str | None]] = {
    0: ("ok", None),  # NORMAL
    1: ("error", "FAILURE"),
    2: ("warning", "CHECK_FUNCTION"),
    3: ("warning", "OFF_SPEC"),
    4: ("warning", "MAINTENANCE_REQUIRED"),
}
_DEVICE_HEALTH_BY_KEY = {
    "normal": 0,
    "failure": 1,
    "checkfunction": 2,
    "offspec": 3,
    "maintenancerequired": 4,
}


def _unwrap(raw_val):
    """LocalizedText -> str; alles andere unveraendert."""
    if isinstance(raw_val, ua.LocalizedText):
        return raw_val.Text
    return raw_val


def normalize_device_health(raw_val) -> tuple[str | None, str | None]:
    """
    Bildet einen DI-DeviceHealth-Wert exakt auf (status, error_code) ab.
    Akzeptiert Enum-Integer (0..4), Enum-Namen in gaengiger Schreibweise
    ('CHECK_FUNCTION', 'CheckFunction', ...) sowie LocalizedText.
    Unbekannte Werte -> ("warning", "UNKNOWN_DEVICE_HEALTH_<wert>"), kein Wert -> (None, None).
    """
    raw = _unwrap(raw_val)
    if raw is None:
        return None, None

    code: int | None = None
    if isinstance(raw, bool):
        code = None
    elif isinstance(raw, int):  # inkl. IntEnum
        code = int(raw)
    else:
        text = str(raw).strip()
        if text.lstrip("-").isdigit():
            code = int(text)
        else:
            code = _DEVICE_HEALTH_BY_KEY.get(re.sub(r"[\s_\-]", "", text).lower())

    if code in DEVICE_HEALTH_MAP:
        return DEVICE_HEALTH_MAP[code]
    return "warning", f"UNKNOWN_DEVICE_HEALTH_{raw}"


def normalize_machine_status(raw_val, device_health: bool = False) -> tuple[str | None, str | None]:
    """
    Bildet Status-Werte auf (status, error_code) ab. status in {"ok", "warning", "error"},
    oder None, wenn die Maschine keinen Status meldet: "unbekannt" ist nicht "ok".

    device_health=True : Wert stammt von einem DI-DeviceHealth-Knoten (Enum 0..4, siehe oben).
    device_health=False: generischer Fallback fuer herstellerspezifische Status-Knoten (String-Heuristik;
                         Zahlen 0/1/2 = ok/warning/error ist hier nur eine Heuristik, KEIN DI-Enum).
    """
    if device_health:
        return normalize_device_health(raw_val)

    raw_val = _unwrap(raw_val)
    if raw_val is None or not str(raw_val).strip():
        return None, None

    text = str(raw_val).strip()
    lower = text.lower()

    if lower in ("ok", "normal", "good", "0"):
        return "ok", None

    if lower in (
        "warning",
        "warn",
        "checkfunction",
        "check_function",
        "offspec",
        "off_spec",
        "maintenancerequired",
        "maintenance_required",
        "1",
    ):
        return "warning", text

    if lower in ("error", "failure", "fault", "alarm", "critical", "2"):
        return "error", text

    # Unbekannte nicht-leere Statuswerte konservativ als warning markieren
    return "warning", text


def send_telemetry(
    tenant_id: str,
    box_id: str,
    machine_id: str,
    temp_val: float | None = None,
    parts_val: int | None = None,
    spindle_rotating: bool | None = None,
    operation_hours: float | None = None,
    power_on_hours: float | None = None,
    machinery_item_state: str | None = None,
    machinery_operation_mode: str | None = None,
    status: str | None = None,
    error_code: str | None = None,
) -> None:
    """Sendet, was die Maschine liefert. Fehlende Werte fehlen auch in der Nachricht."""
    telemetry_data: dict[str, object] = {}
    if temp_val is not None:
        telemetry_data["temperature"] = float(temp_val)
    if parts_val is not None:
        telemetry_data["parts_produced"] = int(parts_val)
    if spindle_rotating is not None:
        telemetry_data["spindle_rotating"] = bool(spindle_rotating)
    if operation_hours is not None:
        telemetry_data["operation_hours"] = float(operation_hours)
    if power_on_hours is not None:
        telemetry_data["power_on_hours"] = float(power_on_hours)
    if machinery_item_state:
        telemetry_data["machinery_item_state"] = machinery_item_state
    if machinery_operation_mode:
        telemetry_data["machinery_operation_mode"] = machinery_operation_mode
    if status:
        telemetry_data["status"] = status
    if error_code:
        telemetry_data["error_code"] = error_code

    if not telemetry_data:
        log.warning("Maschine %s liefert gerade keinen lesbaren Wert, nichts gesendet", machine_id)
        return

    payload = {
        "tenant_id": tenant_id,
        "box_id": box_id,
        "machine_id": machine_id,
        "telemetry": telemetry_data,
    }
    response = requests.post(TELEMETRY_URL, json=payload, timeout=3)
    if response.status_code != 200:
        log.warning(
            "Gateway hat Telemetrie abgelehnt für %s: %s - %s",
            machine_id,
            response.status_code,
            response.text,
        )


def send_status_update(
    tenant_id: str,
    machine_id: str,
    status: str,
    error_code: str | None,
) -> bool:
    status_url = f"{BASE_GATEWAY_URL}/v1/machines/{machine_id}/status"
    payload = {
        "tenant_id": tenant_id,
        "status": status,
        "error_code": error_code,
    }
    response = requests.patch(status_url, json=payload, timeout=3)
    if response.status_code != 200:
        log.warning(
            "Gateway hat Status-Update abgelehnt für %s (%s): %s - %s",
            machine_id,
            status,
            response.status_code,
            response.text,
        )
        return False
    return True


async def poll_loop(
    tenant_id: str, box_id: str, machine_id: str, node_name: str, opc_endpoint: str, node_id: str | None = None
):
    last_reported_status_key: tuple[str, str | None] | None = None

    while True:
        client = Client(url=opc_endpoint)
        try:
            async with client:
                log.info("Verbunden mit OPC-UA Server für Maschine %s bei %s", machine_id, opc_endpoint)

                roots = await find_machine_nodes(client, node_id, node_name)
                if not roots:
                    log.warning("Maschinenknoten %s (ID %s) nicht gefunden! Suche erneut in 5s...", node_name, machine_id)
                    await asyncio.sleep(5)
                    continue

                # Jeder Wert ist optional: gelesen wird, was diese Maschine hat
                temp = await first_hit(find_variable_in_subtree, roots, TEMP_NODE_NAMES)
                health = await first_hit(find_variable_in_subtree, roots, HEALTH_NODE_NAMES)
                status = health or await first_hit(find_variable_in_subtree, roots, STATUS_FALLBACK_NAMES)
                parts = await first_hit(find_variable_in_subtree, roots, PARTS_NODE_NAMES)
                spindle = await first_hit(find_variable_in_subtree, roots, SPINDLE_ROTATING_NAMES)
                operation = await first_hit(find_variable_in_subtree, roots, OPERATION_DURATION_NAMES)
                power_on = await first_hit(find_variable_in_subtree, roots, POWER_ON_DURATION_NAMES)
                item_state = await first_hit(find_state_machine_value, roots, MACHINERY_ITEM_STATE_NAMES)
                op_mode = await first_hit(find_state_machine_value, roots, MACHINERY_OPERATION_MODE_NAMES)

                hits = {
                    "Temp": temp, "Status": status, "Teile": parts, "Spindel": spindle, "Betriebsstunden": operation,
                    "Einschaltdauer": power_on, "ItemState": item_state, "OpMode": op_mode,
                }
                if not any(hits.values()):
                    log.warning("Maschine %s (ID %s) hat keinen bekannten Wert. Suche erneut in 5s...", node_name, machine_id)
                    await asyncio.sleep(5)
                    continue
                log.info(
                    "Gebunden für %s an %s (%s)",
                    machine_id,
                    node_name,
                    " | ".join(f"{label}: {hit[1] if hit else 'nein'}" for label, hit in hits.items()),
                )

                while True:
                    try:
                        temp_val = await read_optional(temp, _number)
                        mapped_status, error_code = normalize_machine_status(
                            await read_optional(status, lambda raw: raw), device_health=bool(health)
                        )
                        parts_val = await read_optional(parts, lambda raw: int(_number(raw)))
                        spindle_rotating = await read_optional(spindle, bool)
                        machinery_item_state = await read_optional(item_state, lambda raw: str(raw).strip())
                        machinery_operation_mode = await read_optional(op_mode, lambda raw: str(raw).strip())

                        # 1. Messwerte an /v1/telemetry senden
                        send_telemetry(
                            tenant_id,
                            box_id,
                            machine_id,
                            temp_val,
                            parts_val=parts_val,
                            spindle_rotating=spindle_rotating,
                            operation_hours=await read_optional(operation, _hours),
                            power_on_hours=await read_optional(power_on, _hours),
                            machinery_item_state=machinery_item_state,
                            machinery_operation_mode=machinery_operation_mode,
                            status=mapped_status,
                            error_code=error_code,
                        )

                        # 2. Statuswechsel nur bei Änderung an PATCH /v1/machines/<id>/status melden
                        status_key = (mapped_status, error_code)
                        if mapped_status and status_key != last_reported_status_key:
                            if send_status_update(tenant_id, machine_id, mapped_status, error_code):
                                last_reported_status_key = status_key
                                log.info(
                                    "Statuswechsel gesendet [%s] -> %s (code=%s)",
                                    machine_id,
                                    mapped_status,
                                    error_code,
                                )

                        log.info(
                            "Telemetrie gesendet [%s] -> Temp: %s | Status: %s | Teile: %s | Spindel: %s | State: %s | Mode: %s",
                            machine_id,
                            f"{temp_val:.1f} °C" if temp_val is not None else "-",
                            mapped_status or "-",
                            parts_val if parts_val is not None else "-",
                            spindle_rotating if spindle_rotating is not None else "-",
                            machinery_item_state or "-",
                            machinery_operation_mode or "-",
                        )

                    except Exception as read_err:
                        log.error("Fehler beim Lesen/Senden für %s: %s", machine_id, read_err)
                        break

                    await asyncio.sleep(POLL_INTERVAL)

        except Exception as exc:
            log.warning("OPC-UA Verbindung verloren für %s (%s). Reconnect in 5s...", machine_id, exc)
            await asyncio.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="uretOS Telemetry Poller")
    parser.add_argument("--machine", required=True, help="Machine ID, wie vom Server vergeben")
    parser.add_argument("--node-name", help="Name des Maschinenknotens in OPC-UA (Standard: Machine ID)")
    parser.add_argument("--node-id", help="Knoten, an dem der Scan die Maschine gefunden hat")
    parser.add_argument("--endpoint", required=True, help="OPC-UA Endpoint URL")
    args = parser.parse_args()

    if not BOX_HARDWARE_ID:
        log.error("BOX_HARDWARE_ID fehlt: Diese Box braucht ihre eigene ID, so wie sie in uretOS angelegt ist.")
        raise SystemExit(1)

    log.info("Initialisiere uretOS Telemetrie-Poller für Maschine %s bei %s", args.machine, args.endpoint)
    tenant_id, box_id = bootstrap_configuration()
    asyncio.run(poll_loop(tenant_id, box_id, args.machine, args.node_name or args.machine, args.endpoint, args.node_id))
