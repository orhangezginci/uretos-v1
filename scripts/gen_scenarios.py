#!/usr/bin/env python3
"""
Erzeugt die Szenario-Dateien fuer den virtuellen Shopfloor (scenarios/*.yaml) aus einer kompakten Topologie-Beschreibung.

Warum generiert: scripts/register_full_shopfloor.py liest die Compose-Datei als TEXT mit regulaeren Ausdruecken
(MACHINE_NAME=..., BOX_HARDWARE_ID=...). YAML-Anker oder ${VAR} werden dort nicht aufgeloest, jeder Service muss
vollstaendig ausgeschrieben sein. Bei 30 Maschinen waere das von Hand nicht pflegbar.

Boxen und Initializer werden aus shopfloor.yaml uebernommen (bleiben dort die Quelle der Wahrheit).
Das Szenario "single" ist shopfloor.yaml selbst (8 Server x 1 Maschine) und wird nicht generiert.

Aufruf:   python3 scripts/gen_scenarios.py            schreibt scenarios/*.yaml
          python3 scripts/gen_scenarios.py --check    prueft, ob die Dateien aktuell sind (Exit 1 bei Abweichung)
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT / "shopfloor.yaml"
OUT_DIR = ROOT / "scenarios"

# (Service, Maschinenname, Hersteller, Modell, Seriennummer, Port): wie in shopfloor.yaml
SINGLES = {
    "machine-lathe-01": ("CNC-LATHE-01", "DMG Mori", "NLX 2500", "SN-DMG-01", 4840),
    "machine-lathe-02": ("CNC-LATHE-02", "DMG Mori", "NLX 2500", "SN-DMG-02", 4841),
    "machine-mill-06": ("CNC-MILL-06", "Hermle", "C 42U", "SN-HER-06", 4845),
    "machine-mill-07": ("CNC-MILL-07", "Hermle", "C 42U", "SN-HER-07", 4846),
}

# Gateways: ein OPC-Server mit mehreren Maschinen. (Service, Basisname, Servername, Hersteller, Modell, Seriennummer, Port)
# Der Name enthaelt LATHE bzw. MILL: daran haengt im Simulator der Drehzahlbereich der Spindel.
GATEWAYS = {
    "machine-gw-01": ("GW1-LATHE", "GW1", "DMG Mori", "NLX 2500", "SN-GW1", 4850),
    "machine-gw-02": ("GW2-MILL", "GW2", "Hermle", "C 42U", "SN-GW2", 4851),
    "machine-gw-03": ("GW3-LATHE", "GW3", "DMG Mori", "NLX 2500", "SN-GW3", 4852),
    "machine-gw-04": ("GW4-MILL", "GW4", "Hermle", "C 42U", "SN-GW4", 4853),
    "machine-gw-05": ("GW5-LATHE", "GW5", "DMG Mori", "NLX 2500", "SN-GW5", 4854),
}

SCENARIOS = {
    # 4 Einzelserver + 2 Gateways mit je 3 Maschinen = 10 Maschinen, 2 Boxen (passt in 2 x 5)
    "mixed": {"boxes": 2, "singles": list(SINGLES), "gateways": {"machine-gw-01": 3, "machine-gw-02": 3}},
    # 5 Gateways x 6 Maschinen = 30 Maschinen, 6 Boxen (heutige Grenze: 5 Maschinen pro Box)
    "gateways": {"boxes": 6, "singles": [], "gateways": {k: 6 for k in list(GATEWAYS)[:5]}},
    # wie "gateways", aber nur 2 Boxen: macht die Kapazitaetsgrenze sichtbar (30 Maschinen, 10 Plaetze)
    "overflow": {"boxes": 2, "singles": [], "gateways": {k: 6 for k in list(GATEWAYS)[:5]}},
}

HEADER_NOTE = (
    "# GENERIERT von scripts/gen_scenarios.py, nicht von Hand aendern.\n"
    "# Szenario: {name} ({boxes} Connector-Boxen, {servers} OPC-Server, {machines} Maschinen)\n"
)


def _slice(text: str, start: str, end: str | None) -> str:
    """Textabschnitt von `start` bis vor `end`. Beide Marker muessen am ZEILENANFANG stehen, sonst wuerde z. B.
    "  shopfloor-initializer:" auch in den eingerueckten depends_on-Bloecken der Boxen treffen."""
    m = re.search(r"(?m)^" + re.escape(start), text)
    if not m:
        raise SystemExit(f"Marker nicht gefunden: {start!r}")
    i = m.start()
    if end:
        m2 = re.compile(r"(?m)^" + re.escape(end)).search(text, i + len(start))
        if not m2:
            raise SystemExit(f"Marker nicht gefunden: {end!r}")
        j = m2.start()
    else:
        j = len(text)
    return text[i:j].rstrip() + "\n"


def single_service(svc: str) -> str:
    name, manuf, model, serial, port = SINGLES[svc]
    return f"""  {svc}:
    build: ./tools/opc-machine-sim
    container_name: uretos-{svc}
    environment:
      - MACHINE_NAME={name}
      - MANUFACTURER={manuf}
      - MODEL={model}
      - SERIAL={serial}
      - PORT={port}
    ports:
      - "{port}:{port}"
    networks:
      - default
    restart: unless-stopped
"""


def gateway_service(svc: str, machines: int) -> str:
    base, server, manuf, model, serial, port = GATEWAYS[svc]
    return f"""  {svc}:
    build: ./tools/opc-machine-sim
    container_name: uretos-{svc}
    environment:
      - MACHINES={machines}
      - MACHINE_NAME={base}
      - SERVER_NAME={server}
      - MANUFACTURER={manuf}
      - MODEL={model}
      - SERIAL={serial}
      - PORT={port}
    ports:
      - "{port}:{port}"
    networks:
      - default
    restart: unless-stopped
"""


def generate(name: str, base_text: str) -> str:
    spec = SCENARIOS[name]
    head = _slice(base_text, "name:", "  connector-box-01:")
    box_tpl = _slice(base_text, "  connector-box-01:", "  connector-box-02:")
    init_tpl = _slice(base_text, "  shopfloor-initializer:", None)
    init_block = init_tpl.replace("./shopfloor.yaml:/app/shopfloor.yaml", f"./scenarios/{name}.yaml:/app/shopfloor.yaml")
    if init_block == init_tpl:
        raise SystemExit("Initializer-Volume './shopfloor.yaml:/app/shopfloor.yaml' in shopfloor.yaml nicht gefunden")

    boxes = ""
    for i in range(1, spec["boxes"] + 1):
        boxes += box_tpl.replace("connector-box-01", f"connector-box-{i:02d}").replace("sim-box-01", f"sim-box-{i:02d}")

    machines = sum(spec["gateways"].values()) + len(spec["singles"])
    servers = len(spec["gateways"]) + len(spec["singles"])
    out = HEADER_NOTE.format(name=name, boxes=spec["boxes"], servers=servers, machines=machines)
    out += head + boxes + "\n  # --- OPC-UA MASCHINEN-SIMULATOREN ---\n"
    for svc in spec["singles"]:
        out += single_service(svc) + "\n"
    for svc, n in spec["gateways"].items():
        out += gateway_service(svc, n) + "\n"
    out += init_block
    names = re.findall(r"(?m)^  ([a-z][\w-]*):\s*$", out)
    dup = sorted({n for n in names if names.count(n) > 1 and n != "default"})
    if dup:
        raise SystemExit(f"Szenario {name}: doppelte Service-Namen im Ergebnis: {dup}")
    return out


def main() -> int:
    base_text = BASE.read_text(encoding="utf-8")
    check = "--check" in sys.argv
    bad = 0
    for name in SCENARIOS:
        target = OUT_DIR / f"{name}.yaml"
        text = generate(name, base_text)
        if check:
            if not target.exists() or target.read_text(encoding="utf-8") != text:
                print(f"VERALTET: {target.relative_to(ROOT)}  (python3 scripts/gen_scenarios.py)")
                bad = 1
            else:
                print(f"ok:       {target.relative_to(ROOT)}")
        else:
            OUT_DIR.mkdir(exist_ok=True)
            target.write_text(text, encoding="utf-8")
            print(f"geschrieben: {target.relative_to(ROOT)}")
    return bad


if __name__ == "__main__":
    sys.exit(main())
