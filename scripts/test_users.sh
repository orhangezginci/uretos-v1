#!/usr/bin/env bash
# Runs a test, by default test_users.py, against <SERVICE>-command-service and <SERVICE>-query-service
# on a throwaway RabbitMQ and throwaway databases, without any connection to the running uretOS.
#   docker compose build user-command-service user-query-service && scripts/test_users.sh
set -euo pipefail
SERVICE="${SERVICE:-user}"
TEST="${TEST:-test_users.py}"
SECRETS="${SECRETS:-argon2id\$|c2FsdHNhbHRzYWx0|plain-secret|@firma-a}"  # must not show up in any log
cd "$(dirname "$0")/.."
NAME="uretos-test-users-$$"
cleanup() {
  docker rm -fv "$NAME-command" "$NAME-query" "$NAME-rabbitmq" "$NAME-db" >/dev/null 2>&1 || true
  docker network rm "$NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker network create --internal "$NAME" >/dev/null
docker run -d --name "$NAME-db" --network "$NAME" -e POSTGRES_PASSWORD=test postgres:16-alpine >/dev/null
docker run -d --name "$NAME-rabbitmq" --network "$NAME" \
  -e RABBITMQ_DEFAULT_USER=test -e RABBITMQ_DEFAULT_PASS=test rabbitmq:3.13-management-alpine >/dev/null
# The log, not rabbitmq-diagnostics: that would create the Erlang cookie as root and stop RabbitMQ.
for _ in $(seq 1 60); do
  grep -q "Server startup complete" <<<"$(docker logs "$NAME-rabbitmq" 2>&1)" &&
    docker exec "$NAME-db" pg_isready -q -h 127.0.0.1 && break
  sleep 2
done
docker exec -i "$NAME-db" psql -q -v ON_ERROR_STOP=1 -U postgres <<SQL
CREATE DATABASE system_db;
CREATE DATABASE firma_a;
CREATE DATABASE firma_b;
\c system_db
CREATE TABLE tenants (tenant_id text PRIMARY KEY, postgres_host text, postgres_port int,
                      postgres_user text, postgres_password text, postgres_db text);
INSERT INTO tenants VALUES ('firma-a', '$NAME-db', 5432, 'postgres', 'test', 'firma_a'),
                           ('firma-b', '$NAME-db', 5432, 'postgres', 'test', 'firma_b');
SQL
RABBIT="amqp://test:test@$NAME-rabbitmq:5672/"
DB="postgresql+psycopg://postgres:test@$NAME-db:5432"
for side in command query; do
  docker run -d --name "$NAME-$side" --network "$NAME" -e RABBITMQ_URL="$RABBIT" -e SYSTEM_DB_URL="$DB/system_db" \
    "uretos-v1-$SERVICE-$side-service" >/dev/null
done
sleep 4
result=0
docker run --rm -i --network "$NAME" -e PYTHONDONTWRITEBYTECODE=1 -e RABBITMQ_URL="$RABBIT" -e TEST_DB="$DB" \
  -v "$PWD/contracts/activation_key.py:/app/src/activation_key.py:ro" \
  "uretos-v1-$SERVICE-command-service" python - < "scripts/$TEST" || result=1

logs="$(docker logs "$NAME-command" 2>&1; docker logs "$NAME-query" 2>&1; docker logs "$NAME-db" 2>&1)"
if grep -qE "$SECRETS" <<<"$logs"; then
  echo "FAIL  a secret or hash is in the logs"; result=1
else
  echo "PASS  no secret and no hash in the logs"
fi
[ "$result" = 0 ] || grep -E "$SECRETS" <<<"$logs" | cut -c1-160 | head -5
[ "$result" = 0 ] || { echo "--- service logs"; docker logs "$NAME-command" 2>&1 | grep -v pika | tail -20; }
exit "$result"
