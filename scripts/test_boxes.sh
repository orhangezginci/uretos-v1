#!/usr/bin/env bash
# Runs test_boxes.py: pairing and keys of the connector boxes, on a throwaway environment, see test_users.sh.
#   docker compose build connector-box-{command,query}-service && scripts/test_boxes.sh
SERVICE=connector-box TEST=test_boxes.py SECRETS='[0-9a-f]{64}|a{64}' exec "$(dirname "$0")/test_users.sh"
