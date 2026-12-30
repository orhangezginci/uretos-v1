#!/usr/bin/env bash
# Checks docker-compose.yml: only the gateway and Traefik may be reachable from the network. Starts nothing.
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose config --format json | python3 -c '
import json, sys
OPEN = {("gateway-api", "8080"), ("traefik", "8888")}
ports = [(name, port["published"], port.get("host_ip", "")) for name, service in json.load(sys.stdin)["services"].items()
         for port in service.get("ports", [])]
found = {(name, port) for name, port, address in ports if address not in ("127.0.0.1", "::1")}
for name, port, address in sorted(ports):
    print(port.rjust(6), name.ljust(16), address or "network")
sys.exit(0 if found == OPEN else f"FAILED, open to the network: {sorted(found)}, expected: {sorted(OPEN)}")
'
echo "OK"
