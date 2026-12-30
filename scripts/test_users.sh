#!/usr/bin/env bash
# Runs a test, by default test_users.py, against <SERVICE>-command-service and <SERVICE>-query-service
# on a throwaway RabbitMQ and throwaway databases, without any connection to the running uretOS.
#   docker compose build user-command-service user-query-service && scripts/test_users.sh
set -euo pipefail
SERVICE="${SERVICE:-user}"  # several are possible: "user licence"
WITH_AUTH_API="${WITH_AUTH_API:-}"  # not empty: also start auth-api and run the test in its image
TEST="${TEST:-test_users.py}"
WITH_ADMIN_API="${WITH_ADMIN_API:-}"  # not empty: also start admin-api behind Traefik and run the test on this computer
WITH_SHOPFLOOR="${WITH_SHOPFLOOR:-}"  # not empty: also start crew-api, shopfloor-bff-api and gateway-api, needs WITH_ADMIN_API
IMAGES="${IMAGES:-uretos-v1}"  # first part of the image names
SECRETS="${SECRETS:-argon2id\$|c2FsdHNhbHRzYWx0|plain-secret|@firma-a}"  # must not show up in any log
cd "$(dirname "$0")/.."
NAME="uretos-test-users-$$"
cleanup() {
  docker ps -aq --filter "name=^$NAME-" | xargs docker rm -fv >/dev/null 2>&1 || true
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
CREATE DATABASE firma_c;
\c system_db
CREATE TABLE tenants (tenant_id text PRIMARY KEY, postgres_host text, postgres_port int,
                      postgres_user text, postgres_password text, postgres_db text,
                      status text DEFAULT 'active', created_at timestamptz DEFAULT now(), redis_host text, redis_port int,
                      rabbitmq_vhost text, rabbitmq_user text, rabbitmq_password text);
INSERT INTO tenants (tenant_id, postgres_host, postgres_port, postgres_user, postgres_password, postgres_db) VALUES ('firma-a', '$NAME-db', 5432, 'postgres', 'test', 'firma_a'),
                           ('firma-b', '$NAME-db', 5432, 'postgres', 'test', 'firma_b');
SQL
RABBIT="amqp://test:test@$NAME-rabbitmq:5672/"
DB="postgresql+psycopg://postgres:test@$NAME-db:5432"
containers=("$NAME-db")
for service in $SERVICE; do
  url="$DB/system_db"
  [ "$service" != connector-box ] || url="${url/+psycopg/}"  # uses psycopg without SQLAlchemy
  for side in command query; do
    docker run -d --name "$NAME-$service-$side" --network "$NAME" -e RABBITMQ_URL="$RABBIT" \
      -e SYSTEM_DB_URL="$url" "$IMAGES-$service-$side-service" >/dev/null
    containers+=("$NAME-$service-$side")
  done
done
image="$IMAGES-${SERVICE%% *}-command-service"; code=/app/src
if [ -n "$WITH_AUTH_API" ]; then
  image=$IMAGES-auth-api; code=/app/app
  export AUTH_JWT_SECRET="test-signing-key-test-signing-key-$$"
  docker run -d --name "$NAME-auth" --network "$NAME" -e RABBITMQ_URL="$RABBIT" -e AUTH_JWT_SECRET -e AUTH_COOKIE_SECURE -e AUTH_ACCESS_MINUTES \
    -e AUTH_ALLOWED_ORIGINS="${TEST_ORIGIN:-http://shell.test}" "$image" >/dev/null
  containers+=("$NAME-auth")
fi
if [ -n "$WITH_ADMIN_API" ]; then
  docker run -d --name "$NAME-admin" --network "$NAME" -e RABBITMQ_URL="$RABBIT" "$IMAGES-admin-api" >/dev/null
  docker run -d --name "$NAME-stand-in" --network "$NAME" -e RABBITMQ_URL="$RABBIT" -e DB_HOST="$NAME-db" \
    -v "$PWD/scripts/test_stand_in.py:/app/app/stand_in.py:ro" "$IMAGES-admin-api" python stand_in.py >/dev/null
  containers+=("$NAME-admin" "$NAME-stand-in")
  if [ -n "$WITH_SHOPFLOOR" ]; then
    docker run -d --name "$NAME-crew-api" --network "$NAME" -e RABBITMQ_URL="$RABBIT" "$IMAGES-crew-api" >/dev/null
    docker run -d --name "$NAME-shopfloor" --network "$NAME" -e RABBITMQ_URL="$RABBIT" "$IMAGES-shopfloor-bff-api" >/dev/null
    docker create --name "$NAME-gateway" -p 127.0.0.1::8080 -e RABBITMQ_URL="$RABBIT" \
      -e BOX_KEY_CACHE_SECONDS "$IMAGES-gateway-api" >/dev/null
    docker network connect "$NAME" "$NAME-gateway"
    docker start "$NAME-gateway" >/dev/null
    GATEWAY_URL="http://$(docker port "$NAME-gateway" 8080/tcp)"; export GATEWAY_URL
    containers+=("$NAME-crew-api" "$NAME-shopfloor" "$NAME-gateway")
  fi
  # The routing rules of docker-compose.yml as a file: labels would also reach the running Traefik.
  docker create --name "$NAME-traefik" -p 127.0.0.1::80 traefik:v3.6 --entrypoints.web.address=:80 \
    --providers.file.filename=/rules.yml >/dev/null
  AUTH_ALLOWED_ORIGINS="${TEST_ORIGIN:-http://shell.test}" docker compose config --format json | python3 scripts/traefik_rules.py "$NAME" > "${TMPDIR:-/tmp}/$NAME.json"
  docker cp -q "${TMPDIR:-/tmp}/$NAME.json" "$NAME-traefik:/rules.yml"; rm "${TMPDIR:-/tmp}/$NAME.json"
  docker network connect "$NAME" "$NAME-traefik"
  docker start "$NAME-traefik" >/dev/null
  URETOS_URL="http://$(docker port "$NAME-traefik" 80/tcp)"; export URETOS_URL AUTH_CONTAINER="$NAME-auth" TEST_NAME="$NAME"
fi
sleep 4
result=0
if [ -n "$WITH_ADMIN_API" ]; then
  "${PYTHON:-.venv/bin/python}" "scripts/$TEST" || result=1
else docker run --rm -i --network "$NAME" -e PYTHONDONTWRITEBYTECODE=1 -e RABBITMQ_URL="$RABBIT" -e TEST_DB="$DB" \
  -e AUTH_JWT_SECRET -e AUTH_HOST="$NAME-auth" -v "$PWD/contracts/activation_key.py:$code/activation_key.py:ro" \
  "$image" python - < "scripts/$TEST" || result=1
fi

logs="$(for container in "${containers[@]}"; do docker logs "$container" 2>&1; done)"
if grep -qE "$SECRETS" <<<"$logs"; then
  echo "FAIL  a secret or hash is in the logs"; result=1
else
  echo "PASS  no secret and no hash in the logs"
fi
[ "$result" = 0 ] || grep -E "$SECRETS" <<<"$logs" | cut -c1-160 | head -5
[ "$result" = 0 ] || { echo "--- service logs"; grep -viE "pika|LOG: " <<<"$logs" | tail -30; }
exit "$result"
