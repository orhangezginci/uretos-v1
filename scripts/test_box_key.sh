#!/usr/bin/env bash
# Runs test_box_key.py: the real box software with a simulated machine, on a throwaway environment, see test_users.sh.
#   docker compose build && docker compose -f shopfloor.yaml build connector-box-01 machine-lathe-01 && scripts/test_box_key.sh
export BOX_IMAGE="${BOX_IMAGE:-uretos-shopfloor-connector-box-01}" MACHINE_IMAGE="${MACHINE_IMAGE:-uretos-shopfloor-machine-lathe-01}"
AUTH_ACCESS_MINUTES=60 TEST=test_box_key.py exec "$(dirname "$0")/test_access.sh"
