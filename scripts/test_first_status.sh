#!/usr/bin/env bash
# Runs a test, by default test_first_status.py, on a throwaway database without any connection to the running uretOS.
#   scripts/test_first_status.sh [folder with the services, default: services/]
set -euo pipefail
TEST="${TEST:-test_first_status.py}"
cd "$(dirname "$0")/.."
SERVICES="$(cd "${1:-services}" && pwd)"
NAME="uretos-test-first-status-$$"
trap 'docker rm -fv "$NAME" >/dev/null 2>&1 || true; docker network rm "$NAME" >/dev/null 2>&1 || true' EXIT
docker network create --internal "$NAME" >/dev/null
docker run -d --name "$NAME" --network "$NAME" -e POSTGRES_PASSWORD=test timescale/timescaledb:latest-pg16 >/dev/null
sleep 8  # the image restarts the database once during its first start
docker run --rm -i --network "$NAME" -v "$SERVICES:/services:ro" -e PYTHONDONTWRITEBYTECODE=1 \
  -e TEST_DB_URL="postgresql+psycopg://postgres:test@$NAME:5432/postgres" \
  ${COPY:+-v "$COPY:/copy:ro" -e TEST_COPY=/copy} uretos-v1-machine-command-service python - < "scripts/$TEST"
