import os
import re


GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://localhost:8080")
TENANT_ID = os.environ.get("TENANT_ID", "schwarzwald-metallwaren")
YAML_PATH = os.environ.get("YAML_FILE", "/app/shopfloor.yaml")


# --------------------------------------------------------------------------- #
# Minimal YAML parser for the shopfloor compose structure
# --------------------------------------------------------------------------- #
def _env_from_lines(lines):
    """Extrahiere Key=Value Paare aus einem environment-Block (Liste von Strings)."""
    env = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # Entferne führendes "- " falls vorhanden
        if line.startswith("- "):
            line = line[2:]
        if "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def parse_shopfloor_yaml(path):
    """
    Liest eine shopfloor-*.yaml und gibt zurück:
      boxes:   [{"hardware_id": "..."}, ...]
      machines: [(machine_id, name, manufacturer, model, machine_type, serial), ...]
    """
    if not os.path.exists(path):
        return [], []

    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()

    lines = raw.splitlines()

    boxes = []
    machine_specs = []  # (base_name, count_or_names, manufacturer, model, serial, port)

    i = 0
    while i < len(lines):
        line = lines[i]

        # Service-Definition erkennen: zwei Leerzeichen, Name, Doppelpunkt am Zeilenanfang
        m = re.match(r"^  ([a-zA-Z0-9_-]+):\s*$", line)
        if not m:
            i += 1
            continue

        service_name = m.group(1)

        # Sammle alle Zeilen bis zum nächsten Service (gleiche oder geringere Einrückung)
        block = [line]
        j = i + 1
        while j < len(lines):
            next_line = lines[j]
            # Stop bei nächstem Service auf gleicher Ebene (2 Leerzeichen + name:)
            if re.match(r"^  [a-zA-Z0-9_-]+:\s*$", next_line):
                break
            # Stop bei top-level Keys (keine Einrückung oder weniger)
            if next_line and not next_line.startswith(" ") and not next_line.startswith("\t"):
                break
            block.append(next_line)
            j += 1

        # Umweltvariablen aus dem environment-Block extrahieren
        env = {}
        in_env = False
        env_lines = []
        for bl in block:
            if re.match(r"^\s{4,}environment:\s*$", bl):
                in_env = True
                continue
            if in_env:
                if bl.startswith(" " * 6) and ("-" in bl[:7] or "=" in bl):
                    env_lines.append(bl)
                elif bl.strip() and not bl.startswith(" " * 8):
                    in_env = False
                elif not bl.strip():
                    in_env = False
        env = _env_from_lines(env_lines)

        if service_name.startswith("connector-box-") and "BOX_HARDWARE_ID" in env:
            boxes.append({"hardware_id": env["BOX_HARDWARE_ID"]})

        elif service_name.startswith("machine-") and "MACHINE_NAME" in env:
            machine_specs.append(
                (
                    env["MACHINE_NAME"],
                    env.get("MACHINES"),
                    env.get("MACHINE_NAMES"),
                    env.get("MANUFACTURER", "Unbekannt"),
                    env.get("MODEL", "Unbekannt"),
                    env.get("SERIAL", ""),
                )
            )

        i = j

    return boxes, machine_specs


def expand_machine_names(machine_name, machines=None, machine_names=None):
    """Gleiche Logik wie in scripts/shopfloor_topology.py / opc-machine-sim."""
    if machine_names:
        if isinstance(machine_names, (list, tuple)):
            parsed = [str(x).strip() for x in machine_names if str(x).strip()]
        else:
            parsed = [x.strip() for x in str(machine_names).split(",") if x.strip()]
        if parsed:
            return parsed

    base = str(machine_name).strip()
    if machines not in (None, ""):
        try:
            count = int(machines)
        except (TypeError, ValueError):
            count = 0
        if count > 0:
            width = max(2, len(str(count)))
            return [f"{base}-{i:0{width}d}" for i in range(1, count + 1)]

    return [base]


def build_machine_list(machine_specs):
    """Erzeugt eine Liste von Machine-Dicts aus den geparsten Spezifikationen.

    Hinweis: Die Maschinen-Registrierung uebernimmt der Connector-Box-Poller
    selbst per mDNS-Entdeckung + Autoscan. Dieses Skript registriert nur die
    Boxen, um doppelte Maschinen-IDs (Poller nutzt OPC-UA-Knotennamen, dieses
    Skript wuerde urn:uretos:machine:... erzeugen) zu vermeiden.
    """
    return []


def register_box(hardware_id: str) -> bool:
    """Registriert eine Connector-Box am Gateway (korrekter Endpunkt: /v1/connector-boxes)."""
    import requests
    payload = {"hardware_id": hardware_id, "tenant_id": TENANT_ID}
    try:
        resp = requests.post(f"{GATEWAY_URL}/v1/connector-boxes", json=payload, timeout=10)
        if resp.status_code in (200, 201):
            print(f"  [OK] Box '{hardware_id}' registriert.")
            return True
        if resp.status_code == 400:
            print(f"  [INFO] Box '{hardware_id}' bereits vorhanden (HTTP 400).")
            return True
        print(f"  [WARN] Box '{hardware_id}': HTTP {resp.status_code} - {resp.text}")
        return False
    except Exception as exc:
        print(f"  [ERR] Box '{hardware_id}': {exc}")
        return False


def autoscan_box(hardware_id: str, machines: list[dict]) -> bool:
    """Registriert mehrere Maschinen für eine Box in einem einzigen Autoscan-Aufruf (1:n)."""
    import requests
    if not machines:
        print(f"  [INFO] Keine Maschinen für Box '{hardware_id}' (mDNS-Discovery durch den Poller erfolgt separat).")
        return True
    payload = {"hardware_id": hardware_id, "tenant_id": TENANT_ID, "machines": machines}
    try:
        resp = requests.post(f"{GATEWAY_URL}/v1/connector-boxes/autoscan", json=payload, timeout=10)
        if resp.status_code == 200:
            names = ", ".join(m["name"] for m in machines)
            print(f"  [OK] Box '{hardware_id}': {len(machines)} Maschine(n) via Autoscan registriert: {names}")
            return True
        print(f"  [WARN] Autoscan Box '{hardware_id}': HTTP {resp.status_code} - {resp.text}")
        return False
    except Exception as exc:
        print(f"  [ERR] Autoscan Box '{hardware_id}': {exc}")
        return False


def distribute_machines(machines: list[dict], boxes: list[dict]) -> dict:
    """Verteilt Maschinen round-robin auf die Boxen."""
    result = {b["hardware_id"]: [] for b in boxes}
    if not boxes:
        return result
    for idx, m in enumerate(machines):
        box = boxes[idx % len(boxes)]
        result[box["hardware_id"]].append(m)
    return result


def register_full_shopfloor():
    print(f"Lese Shopfloor-Topologie aus {YAML_PATH} ...")
    boxes, machine_specs = parse_shopfloor_yaml(YAML_PATH)

    if not boxes:
        print("  [WARN] Keine Connector-Boxen in der Topologie gefunden.")
    if not machine_specs:
        print("  [WARN] Keine OPC-UA-Maschinen-Server in der Topologie gefunden.")

    machines = build_machine_list(machine_specs)
    print(f"  Gefunden: {len(boxes)} Box(en), {len(machines)} Maschine(n) in der Topologie definiert.")
    print("  Maschinen-Registrierung ueberlaesst das Skript den Connector-Box-Pollern (mDNS + Autoscan).")

    print(f"1. Registriere Connector-Boxen für Tenant '{TENANT_ID}' am Gateway ...")
    for box in boxes:
        register_box(box["hardware_id"])

    print("Virtueller Shopfloor erfolgreich über die Gateway-API eingerichtet!")


if __name__ == "__main__":
    register_full_shopfloor()
