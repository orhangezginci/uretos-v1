#!/usr/bin/env python3
"""
Liest die aufgeloeste Compose-Konfiguration (docker compose config --format json, per stdin) und liefert die
Topologie des virtuellen Shopfloors als JSON:

  {"boxes":   [{"hardware_id": "sim-box-01", "container": "uretos-connector-box-01",
                "mac_address": "AA:BB:CC:DD:EE:01"}, ...],
   "servers": [{"service": "machine-gw-01", "container": "uretos-machine-gw-01", "server_name": "GW1",
                "machines": ["GW1-LATHE-01", ...]}, ...],
   "expected": 30}

Die Maschinennamen werden mit derselben Regel gebildet wie im Simulator (MACHINES / MACHINE_NAMES), siehe
expand_machine_names.
"""
from __future__ import annotations

import json
import re
import sys


def expand_machine_names(machine_name, machines=None, machine_names=None):
    """Gleiche Logik wie im Simulator (tools/opc-machine-sim)."""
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


def norm_machine_name(value) -> str:
    """Vergleichsform eines Maschinennamens: URN-Praefix weg, Leerzeichen/Unterstriche -> '-', kleingeschrieben."""
    s = str(value)
    if s.startswith("urn:"):
        s = s.rsplit(":", 1)[-1]
    return re.sub(r"[\s_]+", "-", s.strip()).lower()


def _env(service: dict) -> dict:
    env = service.get("environment") or {}
    if isinstance(env, list):  # ["KEY=VALUE", ...]
        env = dict(item.split("=", 1) for item in env if "=" in item)
    return {k: ("" if v is None else str(v)) for k, v in env.items()}


def topology_from_config(cfg: dict) -> dict:
    boxes, servers = [], []
    for name, svc in sorted((cfg.get("services") or {}).items()):
        env = _env(svc)
        if name.startswith("connector-box-") and "BOX_HARDWARE_ID" in env:
            boxes.append({"hardware_id": env["BOX_HARDWARE_ID"], "container": svc.get("container_name") or name,
                          "mac_address": svc.get("mac_address") or ""})
        elif name.startswith("machine-") and "MACHINE_NAME" in env:
            names = expand_machine_names(env["MACHINE_NAME"], env.get("MACHINES"), env.get("MACHINE_NAMES"))
            servers.append(
                {
                    "service": name,
                    "container": svc.get("container_name") or name,
                    "server_name": env.get("SERVER_NAME") or env["MACHINE_NAME"],
                    "machines": names,
                }
            )
    boxes.sort(key=lambda b: b["hardware_id"])
    return {"boxes": boxes, "servers": servers, "expected": sum(len(s["machines"]) for s in servers)}


def main() -> int:
    topo = topology_from_config(json.load(sys.stdin))
    if not topo["boxes"] or not topo["servers"]:
        print("Keine Connector-Boxen oder Maschinen-Server in der Compose-Konfiguration gefunden", file=sys.stderr)
        return 1
    print(json.dumps(topo))
    return 0


if __name__ == "__main__":
    sys.exit(main())
