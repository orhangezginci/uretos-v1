#!/usr/bin/env bash
# Runs test_status_table.py on a throwaway database, see test_first_status.sh.
#   [COPY=/path/to/copied/rows] scripts/test_status_table.sh [folder with the services]
TEST=test_status_table.py exec "$(dirname "$0")/test_first_status.sh" "$@"
