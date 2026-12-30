#!/usr/bin/env bash
# Runs test_access.py: who gets the data of which customer, on a throwaway environment, see test_users.sh.
# Needs .venv with tools/admin-panel/requirements.txt.
#   docker compose build && scripts/test_access.sh
export AUTH_ACCESS_MINUTES="${AUTH_ACCESS_MINUTES:-1}"  # the test waits for the end of a token
export BOX_KEY_CACHE_SECONDS="${BOX_KEY_CACHE_SECONDS:-2}"  # and until a blocked box is shut out
AUTH_COOKIE_SECURE=false SERVICE="user licence tenant connector-box machine lov crew" WITH_AUTH_API=1 WITH_ADMIN_API=1 \
  WITH_SHOPFLOOR=1 TEST="${TEST:-test_access.py}" SECRETS='argon2id\$|geheim|eyJ|@firma-|([2-9A-HJ-NP-Z]{5}-){3}' \
  exec "$(dirname "$0")/test_users.sh"
