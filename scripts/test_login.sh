#!/usr/bin/env bash
# Runs test_login.py against auth-api with the user and licence services on a throwaway environment, see test_users.sh.
#   docker compose build auth-api {user,licence}-{command,query}-service && scripts/test_login.sh
SERVICE="user licence" WITH_AUTH_API=1 TEST=test_login.py SECRETS='argon2id\$|[0-9a-f]{64}|geheim|eyJ|@firma-|K7M4P' \
  exec "$(dirname "$0")/test_users.sh"
