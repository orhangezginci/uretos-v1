#!/usr/bin/env bash
# Runs test_admin.py: Traefik, auth-api, admin-api and the admin panel on a throwaway environment, see test_users.sh.
# Needs .venv with tools/admin-panel/requirements.txt.
#   docker compose build auth-api admin-api {user,licence,tenant,connector-box}-{command,query}-service && scripts/test_admin.sh
AUTH_COOKIE_SECURE=false SERVICE="user licence tenant connector-box" WITH_AUTH_API=1 WITH_ADMIN_API=1 TEST="${TEST:-test_admin.py}" \
  SECRETS='argon2id\$|[0-9a-f]{64}|geheim|eyJ|geheim-broker|@firma-|([2-9A-HJ-NP-Z]{5}-){3}' exec "$(dirname "$0")/test_users.sh"
