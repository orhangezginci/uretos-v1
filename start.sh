#!/usr/bin/env bash
set -e

usage() {
    cat <<'USAGE'
Startet uretOS und den virtuellen Shopfloor von Grund auf neu. ACHTUNG: Der Demo-Kunde wird mit allen Daten gelöscht.
Nur uretOS, ohne Simulatoren und ohne etwas zu löschen:  docker compose up -d

Verwendung: ./start.sh [szenario] | ./start.sh -f <shopfloor-datei>

Szenarien des virtuellen Shopfloors (Standard: single):
  single    8 OPC-Server mit je 1 Maschine, 2 Boxen                     (wie bisher, shopfloor.yaml)
  mixed     4 Einzelserver + 2 Gateways mit je 3 Maschinen = 10 Maschinen, 2 Boxen
  gateways  5 Gateways mit je 6 Maschinen = 30 Maschinen, 6 Boxen
  overflow  wie gateways, aber nur 2 Boxen: macht die Kapazitaetsgrenze (5 Maschinen pro Box) sichtbar

Optionen:
  -f, --shopfloor-file <datei>  Direkte Angabe einer shopfloor-*.yaml Topologie-Datei
                                (z. B. shopfloor.yaml.1, shopfloor.yaml.2, shopfloor.yaml.3)

Die Szenario-Dateien (scenarios/*.yaml) werden von scripts/gen_scenarios.py erzeugt.
USAGE
}

# Argumente parsen
SHOPFLOOR_FILE=""
SCENARIO="single"
while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        -f|--shopfloor-file)
            shift
            if [ $# -eq 0 ]; then
                echo "[FEHLER] -f erfordert einen Dateipfad."
                echo
                usage
                exit 1
            fi
            SHOPFLOOR_FILE="$1"
            SCENARIO="custom"
            ;;
        *)
            SCENARIO="$1"
            ;;
    esac
    shift
done

if [ -n "$SHOPFLOOR_FILE" ]; then
    # Direkte Dateiangabe via -f
    :
elif [ "$SCENARIO" = "single" ]; then
    SHOPFLOOR_FILE="shopfloor.yaml"
elif [ "$SCENARIO" = "mixed" ] || [ "$SCENARIO" = "gateways" ] || [ "$SCENARIO" = "overflow" ]; then
    SHOPFLOOR_FILE="scenarios/${SCENARIO}.yaml"
else
    echo "[FEHLER] Unbekanntes Szenario '$SCENARIO'"
    echo
    usage
    exit 1
fi
# Der virtuelle Shopfloor ist ein eigenes Compose-Projekt; Pfade in der Datei gelten ab dem Projektordner
SHOPFLOOR=(docker compose --project-directory . -f "$SHOPFLOOR_FILE")

TENANT_ID="schwarzwald-metallwaren"
GATEWAY_URL="http://localhost:8080"

echo "============================================================"
echo "  uretOS Shopfloor - 100% Automated Clean Startup"
echo "  Szenario: ${SCENARIO} (${SHOPFLOOR_FILE})"
echo "============================================================"

# 0. Szenario-Datei erzeugen und Compose-Konfiguration pruefen, bevor irgendetwas gestoppt wird
if [ "$SCENARIO" != "single" ] && [ "$SCENARIO" != "custom" ]; then
    python3 scripts/gen_scenarios.py >/dev/null
fi
if ! CONFIG_ERR=$(docker compose config --quiet 2>&1 && "${SHOPFLOOR[@]}" config --quiet 2>&1); then
    echo "[FEHLER] docker compose kann uretOS oder das Szenario '${SCENARIO}' nicht laden:"
    echo "$CONFIG_ERR"
    exit 1
fi

# Topologie aus der aufgeloesten Compose-Konfiguration: Boxen, OPC-Server, erwartete Maschinen
TOPOLOGY=$("${SHOPFLOOR[@]}" config --format json | python3 scripts/shopfloor_topology.py) || {
    echo "[FEHLER] Topologie konnte nicht ermittelt werden (scripts/shopfloor_topology.py)"
    exit 1
}
EXPECTED=$(printf '%s' "$TOPOLOGY" | python3 -c 'import sys, json; print(json.load(sys.stdin)["expected"])')
BOX_LIST=$(printf '%s' "$TOPOLOGY" | python3 -c 'import sys, json; [print(b["hardware_id"], b["container"]) for b in json.load(sys.stdin)["boxes"]]')
POLLERS=$(printf '%s\n' "$BOX_LIST" | awk '{printf "%s%s=%s", sep, $1, $2; sep=" "}')
echo " -> Topologie: $(printf '%s\n' "$BOX_LIST" | grep -c .) Boxen, $(printf '%s' "$TOPOLOGY" | python3 -c 'import sys, json; print(len(json.load(sys.stdin)["servers"]))') OPC-Server, ${EXPECTED} Maschinen"

# 1. Shopfloor und uretOS komplett stoppen und Volumes bereinigen
#    (--remove-orphans entfernt auch Container eines anderen Szenarios)
echo "[1/6] Bereinige Shopfloor, uretOS und Volumes..."
"${SHOPFLOOR[@]}" down --remove-orphans >/dev/null 2>&1 || true
docker compose down -v --remove-orphans >/dev/null 2>&1 || true

# 2. uretOS frisch bauen und starten, noch ohne Shopfloor
echo "[2/6] Starte uretOS (Build & Up)..."
docker compose up --build -d

# 3. Warten, bis die Dienste ihre Tabellen angelegt haben und alle Queues abgehört werden
echo "[3/6] Warte auf Bereitschaft der uretOS-Dienste..."
uretos_ready() {
    docker exec uretos-system-postgres psql -U uretos_system -d uretos_system -c \
        "SELECT 1 FROM tenants, connector_boxes LIMIT 1" >/dev/null 2>&1 || return 1
    local queues
    queues=$(docker exec uretos-rabbitmq rabbitmqctl -q list_queues name consumers 2>/dev/null) || return 1
    # Je Dienst eine Queue; ohne Empfänger gingen die Befehle unten verloren
    for service in tenant-provisioning-service tenant-command-service connector-box-command-service machine_command; do
        printf '%s\n' "$queues" | grep "^$service" | grep -qv "[[:space:]]0$" || return 1
    done
}
for i in $(seq 1 60); do
    uretos_ready && break
    if [ "$i" -eq 60 ]; then
        echo "[FEHLER] uretOS ist nach 2 Minuten nicht bereit (docker compose ps, docker compose logs)"
        exit 1
    fi
    sleep 2
done

echo " -> Bereinige alte Einträge in der System-DB..."
docker exec -i uretos-system-postgres psql -U uretos_system -d uretos_system -c \
    "DELETE FROM connector_boxes WHERE tenant_id='$TENANT_ID'; DELETE FROM tenants WHERE tenant_id='$TENANT_ID';"

# 4. Tenant provisionieren (inkl. Host-Cleanup für Postgres & Redis)
echo "[4/6] Provisioniere Tenant '$TENANT_ID'..."
PREFIX="tenant-${TENANT_ID}"

CONTAINER_IDS=$(docker ps -aq --filter "name=${PREFIX}")
if [ -n "$CONTAINER_IDS" ]; then
    docker rm -f -v ${CONTAINER_IDS} >/dev/null 2>&1 || true
fi

VOLUME_NAMES=$(docker volume ls -q --filter "name=${PREFIX}")
if [ -n "$VOLUME_NAMES" ]; then
    docker volume rm -f ${VOLUME_NAMES} >/dev/null 2>&1 || true
fi

# Warten bis Gateway API erreichbar ist
until curl -s "${GATEWAY_URL}/healthz" >/dev/null 2>&1; do
    sleep 2
done

RESPONSE=$(curl -s -w "\n%{http_code}" -X POST "${GATEWAY_URL}/v1/tenants" \
     -H "Content-Type: application/json" \
     -d "{\"tenant_id\": \"${TENANT_ID}\"}")
HTTP_BODY=$(echo "$RESPONSE" | head -n 1)
HTTP_CODE=$(echo "$RESPONSE" | tail -n 1)

if [ "$HTTP_CODE" -eq 200 ] || [ "$HTTP_CODE" -eq 201 ] || [ "$HTTP_CODE" -eq 202 ]; then
    echo " -> Tenant erfolgreich provisioniert (HTTP ${HTTP_CODE})."
else
    echo " -> [FEHLER] Provisionierung fehlgeschlagen (HTTP ${HTTP_CODE}): $HTTP_BODY"
    exit 1
fi

echo " -> Warte 10 Sekunden auf Stabilität des Tenant-Containers..."
sleep 10

# 5. Boxen automatisch registrieren und pairen (mit Retry-Schleife)
#    Die Boxen stammen aus der Compose-Konfiguration (BOX_HARDWARE_ID der connector-box-NN-Services).
#    Dateideskriptor 3: verhindert, dass Befehle in der Schleife die Box-Liste von stdin verbrauchen.
while read -r BOX _CONTAINER <&3; do
    echo "[5/6] Registriere und paire Box automatisch: $BOX..."
    MAC_ADDRESS="AA:BB:CC:DD:EE:$(echo "$BOX" | tr -dc '0-9' | fold -w2 | head -n1)"
    [ -z "$MAC_ADDRESS" ] && MAC_ADDRESS="AA:BB:CC:DD:EE:01"

    # Warten bis das Gateway die Box-Registrierung annehmen kann
    until curl -s -o /dev/null -w "%{http_code}" -X POST "${GATEWAY_URL}/v1/connector-boxes" \
         -H "Content-Type: application/json" \
         -d "{\"hardware_id\": \"${BOX}\", \"mac_address\": \"${MAC_ADDRESS}\", \"tenant_id\": \"${TENANT_ID}\"}" | grep -E "200|201|400" >/dev/null; do
        sleep 2
    done
done 3<<< "$BOX_LIST"

# Pairing direkt nacheinander, damit sich die Boxen beim Start gegenseitig als gepairt sehen
while read -r BOX _CONTAINER <&3; do
    curl -s -X POST "${GATEWAY_URL}/v1/connector-boxes/pair" \
         -H "Content-Type: application/json" \
         -d "{\"hardware_id\": \"${BOX}\"}" >/dev/null
done 3<<< "$BOX_LIST"

# 6. Shopfloor starten: Die Boxen sind jetzt gepairt, finden die Maschinen selbst und melden sie an
echo "[6/6] Starte virtuellen Shopfloor (${SHOPFLOOR_FILE})..."
"${SHOPFLOOR[@]}" up --build -d

# Warten, bis die Maschinenzuweisung im Gateway stabil ist (Anzahl in Folge unverändert, max. 180s).
# Stimmt die Anzahl mit dem Szenario überein, genügen 4 stabile Messungen; sonst (z. B. Szenario "overflow")
# wird nach 10 stabilen Messungen aufgegeben.
echo " -> Warte auf stabile Maschinenzuweisung im Gateway (erwartet: ${EXPECTED} Maschinen)..."
machine_count() {
    python3 - "$GATEWAY_URL" "$TENANT_ID" <<'PYEOF'
import json, sys, urllib.request
try:
    with urllib.request.urlopen(f"{sys.argv[1]}/v1/machines?tenant_id={sys.argv[2]}", timeout=10) as r:
        print(len(json.load(r)))
except Exception:
    print(-1)
PYEOF
}
LAST_COUNT=-1; STABLE=0
for _ in $(seq 1 60); do
    COUNT=$(machine_count)
    if [ "$COUNT" -gt 0 ] && [ "$COUNT" = "$LAST_COUNT" ]; then STABLE=$((STABLE + 1)); else STABLE=0; fi
    if [ "$COUNT" = "$EXPECTED" ]; then NEED=4; else NEED=10; fi
    [ "$STABLE" -ge "$NEED" ] && break
    LAST_COUNT="$COUNT"
    sleep 3
done

VERIFY_FAILED=0
if [ -f "./verify_autoscan_db.sh" ]; then
    ./verify_autoscan_db.sh "$TENANT_ID" "$EXPECTED" || VERIFY_FAILED=1
fi

# ------------------------------------------------------------------
# Abschlussreport: Quelle der Wahrheit ist das Gateway (Boxen + zugewiesene Maschinen)
# ------------------------------------------------------------------
GATEWAY_URL="$GATEWAY_URL" TENANT_ID="$TENANT_ID" POLLERS="$POLLERS" TOPOLOGY="$TOPOLOGY" \
    EXPECTED="$EXPECTED" SCENARIO="$SCENARIO" VERIFY_FAILED="$VERIFY_FAILED" \
    python3 scripts/shopfloor_report.py

# ------------------------------------------------------------------
# Zusätzliche Tools im Hintergrund starten
# ------------------------------------------------------------------

# 1. sim-control (Python-Server, Port 8099) – nutzt Projekt-Venv .venv/bin/activate
if [ -f "tools/sim-ctrl/server.py" ]; then
    echo " -> Starte sim-control (tools/sim-ctrl/server.py) auf http://127.0.0.1:8099 ..."
    ( source .venv/bin/activate && python tools/sim-ctrl/server.py ) > /tmp/sim-control.log 2>&1 &
    SIM_CONTROL_PID=$!
    echo "    sim-control PID: $SIM_CONTROL_PID (Log: /tmp/sim-control.log)"
fi

# 2. shopfloor-stream-poc (statischer HTTP-Server via python3 -m http.server, Port 8000)
if [ -d "tools/shopfloor-stream-poc" ]; then
    echo " -> Starte shopfloor-stream-poc (python3 -m http.server) auf http://127.0.0.1:8000 ..."
    ( cd tools/shopfloor-stream-poc && python3 -m http.server 8000 ) > /tmp/shopfloor-stream-poc.log 2>&1 &
    STREAM_POC_PID=$!
    echo "    shopfloor-stream-poc PID: $STREAM_POC_PID (Log: /tmp/shopfloor-stream-poc.log)"
fi

# 3. uretos-cockpit (Vite dev server, Port 3000) – im ../uretos-cockpit Verzeichnis
COCKPIT_DIR="../uretos-cockpit"
if [ -d "$COCKPIT_DIR" ] && [ -f "$COCKPIT_DIR/package.json" ]; then
    if command -v npm >/dev/null 2>&1; then
        echo " -> Starte uretos-cockpit (npm run dev) auf http://127.0.0.1:3000 ..."
        ( cd "$COCKPIT_DIR" && npm run dev ) > /tmp/uretos-cockpit.log 2>&1 &
        COCKPIT_PID=$!
        echo "    uretos-cockpit PID: $COCKPIT_PID (Log: /tmp/uretos-cockpit.log)"
    else
        echo " -> WARNUNG: npm nicht gefunden, uretos-cockpit wird nicht gestartet."
    fi
fi
