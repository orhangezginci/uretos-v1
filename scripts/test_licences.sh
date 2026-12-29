#!/usr/bin/env bash
# Runs test_licences.py on a throwaway environment, see test_users.sh.
#   docker compose build licence-command-service licence-query-service && scripts/test_licences.sh
SERVICE=licence TEST=test_licences.py SECRETS='[0-9a-f]{64}|plain-secret|203\.0\.113' exec "$(dirname "$0")/test_users.sh"
