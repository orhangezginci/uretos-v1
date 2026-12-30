#!/usr/bin/env bash
set -e

# Parameter prüfen
if [ -z "$1" ] || [ -z "$2" ]; then
    echo "[ERROR] Bitte Tenant-ID und Hardware-ID der Box angeben!"
    echo "Verwendung: $0 <tenant_id> <hardware_id>"
    exit 1
fi

TENANT_ID="$1"
HARDWARE_ID="$2"
# Fiktive aber eindeutige MAC-Adresse basierend auf der Hardware-ID für Tests
MAC_ADDRESS="AA:BB:CC:DD:EE:$(echo $HARDWARE_ID | tr -dc '0-9' | fold -w2 | head -n1)"
[ -z "$MAC_ADDRESS" ] && MAC_ADDRESS="AA:BB:CC:DD:EE:01"

echo "============================================================"
echo "  uretOS Box Registration - Box: ${HARDWARE_ID}"
echo "============================================================"

# Box registrieren
echo "Registriere Box '${HARDWARE_ID}' für Tenant '${TENANT_ID}'..."
if ! docker exec uretos-admin-api python operator_cli.py create-box "$TENANT_ID" "$HARDWARE_ID" "$MAC_ADDRESS"; then
    echo "[FAIL] Registrierung fehlgeschlagen."
    exit 1
fi

echo -e "\n[SUCCESS] Box '${HARDWARE_ID}' ist angelegt. Sie pairt sich beim ersten Start selbst, wenn ihre MAC-Adresse ${MAC_ADDRESS} ist."
