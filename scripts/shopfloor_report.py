#!/usr/bin/env python3
"""
Abschlussreport des virtuellen Shopfloors. Quelle der Wahrheit ist das Gateway (Boxen + zugewiesene Maschinen).

Aufruf durch start.sh, Konfiguration per Umgebungsvariablen:
  GATEWAY_URL, TENANT_ID     Gateway und Tenant
  POLLERS                    "hardware_id=container ..." (laeuft fuer jede Box ein Poller-Container?)
  TOPOLOGY                   JSON von scripts/shopfloor_topology.py (Boxen, OPC-Server, erwartete Maschinen)
  EXPECTED, SCENARIO         erwartete Maschinenzahl und Szenarioname
  VERIFY_FAILED=1            verify_autoscan_db.sh hat einen Fehler gemeldet
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopfloor_topology import norm_machine_name as norm  # noqa: E402

gw = os.environ["GATEWAY_URL"].rstrip("/")
tenant = os.environ["TENANT_ID"]
scenario = os.environ.get("SCENARIO", "single")
expected = int(os.environ.get("EXPECTED") or 0)
topo = json.loads(os.environ.get("TOPOLOGY") or "{}")
servers = topo.get("servers", [])
warnings = []


def get(path):
    with urllib.request.urlopen(gw + path, timeout=15) as r:
        return json.load(r)


def first(d, keys, default="?"):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return default


try:
    boxes = sorted((b for b in get("/v1/connector-boxes") if b.get("tenant_id") == tenant),
                   key=lambda b: str(b.get("hardware_id")))
except Exception as exc:
    boxes = []
    warnings.append(f"Boxen konnten nicht vom Gateway gelesen werden: {exc}")

try:
    tenant_machines = get(f"/v1/machines?tenant_id={tenant}")
except Exception as exc:
    tenant_machines = []
    warnings.append(f"Maschinenliste konnte nicht gelesen werden: {exc}")

NAME_KEYS = ("name", "machine_name", "machine_id", "uid", "id")
rows = []  # (box, [machines])
for b in boxes:
    hw = b.get("hardware_id")
    try:
        machines = get(f"/v1/connector-boxes/{hw}/machines")
    except Exception as exc:
        machines = []
        warnings.append(f"Box {hw}: Maschinen konnten nicht gelesen werden ({exc})")
    rows.append((b, machines))

assigned_names = {}
for b, machines in rows:
    for m in machines:
        assigned_names.setdefault(first(m, NAME_KEYS), []).append(b.get("hardware_id"))

for b, machines in rows:
    if b.get("status") != "paired":
        warnings.append(f"Box {b.get('hardware_id')}: Status ist '{b.get('status')}' statt 'paired'")
    if not machines:
        warnings.append(f"Box {b.get('hardware_id')}: keine Maschinen zugewiesen")
for name, owners in assigned_names.items():
    if len(owners) > 1:
        warnings.append(f"Maschine {name} ist mehreren Boxen zugewiesen: {', '.join(map(str, owners))}")
unassigned = sorted({first(m, NAME_KEYS) for m in tenant_machines} - set(assigned_names))
if unassigned:
    shown = ", ".join(unassigned[:8]) + (f" ... (+{len(unassigned) - 8})" if len(unassigned) > 8 else "")
    warnings.append(f"{len(unassigned)} Maschine(n) ohne Box-Zuweisung: {shown}")
if not boxes:
    warnings.append("Keine Connector-Boxen für diesen Tenant gefunden")

# Abgleich mit dem Szenario (Compose-Konfiguration)
if expected and len(tenant_machines) != expected:
    warnings.append(f"Szenario '{scenario}' erwartet {expected} Maschinen, im Tenant sind {len(tenant_machines)}")
known = {norm(n) for s in servers for n in s["machines"]}
foreign = sorted({str(first(m, NAME_KEYS)) for m in tenant_machines if known and norm(first(m, NAME_KEYS)) not in known})
if foreign:
    shown = ", ".join(foreign[:6]) + (f" ... (+{len(foreign) - 6})" if len(foreign) > 6 else "")
    warnings.append(f"Maschinen im Tenant, die nicht zum Szenario gehören (Altdaten?): {shown}")
if os.environ.get("VERIFY_FAILED") == "1":
    warnings.append("verify_autoscan_db.sh hat einen Fehler gemeldet (Ausgabe weiter oben)")

# Läuft für jede Box wirklich ein Poller-Container? (Maschinen können zugewiesen sein, ohne dass jemand pollt)
poller_running = {}
poller_container = {}
for pair in os.environ.get("POLLERS", "").split():
    hw, _, container = pair.partition("=")
    poller_container[hw] = container
    try:
        out = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", container],
                             capture_output=True, text=True, timeout=15)
        poller_running[hw] = (out.returncode == 0 and out.stdout.strip() == "true")
    except Exception:
        pass  # kein docker verfügbar -> keine Aussage
for hw, running in poller_running.items():
    if not running:
        warnings.append(f"Box {hw}: Poller-Container {poller_container[hw]} läuft nicht (docker logs {poller_container[hw]})")

line = "=" * 60
print(line)
print("  [SUCCESS] uretOS Shopfloor erfolgreich gestartet!" if not warnings
      else "  [ACHTUNG] uretOS Shopfloor gestartet - mit Hinweisen (siehe unten)")
print(line)
print()
print("📊 SHOPFLOOR-REPORT")
print("-" * 60)
print(f"  Szenario: {scenario}")
print(f"  Tenant:   {tenant}")
print(f"  Gateway:  {gw}")
dist = " : ".join(str(len(m)) for _, m in rows) or "-"
count_txt = f"{len(tenant_machines)}" + (f" (erwartet: {expected})" if expected else "")
srv_txt = f" | OPC-Server: {len(servers)}" if servers else ""
print(f"  Boxen:    {len(boxes)}{srv_txt} | Maschinen im Tenant: {count_txt} | Verteilung: {dist}")
print("-" * 60)
for b, machines in rows:
    hw = b.get("hardware_id")
    details = [f"Status: {b.get('status')}", f"zugewiesen: {len(machines)}"]
    if b.get("license_status"):
        details.insert(1, f"Lizenz: {b.get('license_status')}")
    if b.get("max_machines") is not None:
        details.insert(2, f"max. {b.get('max_machines')} Maschinen")
    if hw in poller_running:
        details.append("Poller: " + ("läuft" if poller_running[hw] else "GESTOPPT"))
    print(f"  [Box] {hw}  ({', '.join(details)})")
    if machines:
        for m in sorted(machines, key=lambda x: str(first(x, NAME_KEYS))):
            ep = first(m, ("endpoint_url", "endpoint"), "")
            st = first(m, ("status",), "")
            print(f"       └── ⚙️  {first(m, NAME_KEYS):<16} {ep}{('  [' + str(st) + ']') if st else ''}")
    else:
        print("       └── (keine Maschinen zugewiesen)")
    print()

# OPC-Server: welche Box pollt welchen Server? (nur sinnvoll, wenn ein Server mehrere Maschinen hat)
if any(len(s["machines"]) > 1 for s in servers):
    by_norm = {norm(k): v for k, v in assigned_names.items()}
    print("  OPC-Server (Maschinen je Server -> pollende Boxen)")
    for s in servers:
        owners = Counter(hw for n in s["machines"] for hw in by_norm.get(norm(n), []))
        free = sum(1 for n in s["machines"] if not by_norm.get(norm(n)))
        parts = [f"{hw}: {n}" for hw, n in sorted(owners.items())]
        if free:
            parts.append(f"nicht zugewiesen: {free}")
        split = "  <- von mehreren Boxen gepollt (mehrere Sessions zum selben Server)" if len(owners) > 1 else ""
        print(f"    [Server] {s['server_name']:<14} {len(s['machines'])} Maschinen -> {', '.join(parts) or '-'}{split}")
    print()
if warnings:
    print("  ⚠️  Hinweise:")
    for w in warnings:
        print(f"     - {w}")
    print()
print("-" * 60)
first_container = next(iter(poller_container.values()), None) or (topo.get("boxes") or [{}])[0].get("container", "uretos-connector-box-01")
print(f"  Live-Logs: docker logs -f {first_container}   (bzw. die anderen Box-Container)")
print(line)
