"""
E2E test: REST -> shopfloor-bff-api -> RabbitMQ -> lov-query-service -> system_db.

Run from the repo root while the stack is up:
  python3 scripts/test_lov_e2e.py
"""
import json
import subprocess
import sys

# Runs inside shopfloor-bff-api, behind the login that Traefik checks
FETCH = """
import sys, urllib.error, urllib.request
request = urllib.request.Request(sys.argv[1], headers={"X-Uretos-Tenant": "schwarzwald-metallwaren"})
try:
    answer = urllib.request.urlopen(request, timeout=30)
except urllib.error.HTTPError as error:
    answer = error
print(answer.status, answer.read().decode())
"""


def get(query):
    command = ["docker", "compose", "exec", "-T", "shopfloor-bff-api", "python", "-c", FETCH,
               f"http://localhost:8080/api/v1/shopfloor/lov?{query}"]
    status, body = subprocess.run(command, capture_output=True, text=True, check=True).stdout.split(" ", 1)
    return int(status), json.loads(body)


def db_rows(language_code):
    """Reads the roles straight from system_db, as the reference."""
    sql = (
        "SELECT group_id, value FROM lov WHERE lov_type = 'crew_role' "
        f"AND language_code = '{language_code}' ORDER BY sort_order, group_id"
    )
    command = ["docker", "compose", "exec", "-T", "system-postgres",
               "psql", "-U", "uretos_system", "-d", "uretos_system", "-tAc", sql]
    out = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    return [{"id": int(i), "value": v} for i, v in (line.split("|", 1) for line in out.splitlines() if line)]


failed = 0


def check(label, ok, detail):
    global failed
    failed += not ok
    print("PASS" if ok else "FAIL", label, "->", detail)


ids = {}
for lang in ("de", "en"):
    status, body = get(f"lov_type=crew_role&lang={lang}")
    items = body.get("items", [])
    ids[lang] = [item["id"] for item in items]
    check(f"{lang} returns 22 roles", status == 200 and len(items) == 22, f"{status} {len(items)}")
    check(f"{lang} matches the database, same order", items == db_rows(lang), items[0]["value"] if items else items)

check("de and en have the same ids", bool(ids["de"]) and ids["de"] == ids["en"], f"{len(ids['de'])} / {len(ids['en'])}")

status, body = get("lang=de")
check("missing lov_type is rejected", status == 422, status)

status, body = get("lov_type=no_such_list&lang=de")
check("unknown list is empty", status == 200 and body.get("items") == [], f"{status} {body.get('items')}")

sys.exit(1 if failed else 0)
