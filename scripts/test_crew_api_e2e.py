"""
E2E test: REST -> crew-api -> RabbitMQ -> crew command/query service -> tenant DB.

Run from the repo root while the stack is up:
  python3 scripts/test_crew_api_e2e.py
"""
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

URL = "http://localhost:8888/api/v1/crew"
TENANT = "schwarzwald-metallwaren"

# Runs inside crew-command-service, which already knows how to reach the tenant DB.
DB_CODE = """
import json, sys
from sqlalchemy import text
from db import get_tenant_engine
action, tenant, name = sys.argv[1:4]
with get_tenant_engine(tenant).begin() as conn:
    if action == "delete":
        conn.execute(text("DELETE FROM crew_members WHERE name = :n"), {"n": name})
    elif action == "delete_requirement":
        conn.execute(text("DELETE FROM crew_machine_requirements WHERE machine_id = :n"), {"n": name})
    elif action == "archived":
        rows = conn.execute(text("SELECT archived_at IS NOT NULL FROM crew_members WHERE name = :n"), {"n": name})
        print(json.dumps([r[0] for r in rows]))
    else:
        rows = conn.execute(text("SELECT member_id, role_id, clearance_level FROM crew_members WHERE name = :n"), {"n": name})
        print(json.dumps([list(r) for r in rows]))
"""


def db(action, name):
    command = ["docker", "compose", "exec", "-T", "crew-command-service", "python", "-c", DB_CODE, action, TENANT, name]
    out = subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()
    return json.loads(out.splitlines()[-1]) if not action.startswith("delete") else None


def post(payload):
    request = urllib.request.Request(URL, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def get_list(tenant_id):
    try:
        with urllib.request.urlopen(f"{URL}?tenant_id={tenant_id}", timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def patch(member_id, changes):
    body = json.dumps({"tenant_id": TENANT, **changes}).encode()
    request = urllib.request.Request(f"{URL}/{member_id}", body, {"Content-Type": "application/json"}, method="PATCH")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def delete(member_id):
    request = urllib.request.Request(f"{URL}/{member_id}?tenant_id={TENANT}", method="DELETE")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, {}
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def send(method, path, body=None):
    """-> (status, answer, headers)"""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"{URL}{path}", data, {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}"), response.headers
    except urllib.error.HTTPError as error:
        return error.code, json.load(error), error.headers


def all_machine_ids():
    with urllib.request.urlopen(f"http://localhost:8888/api/v1/shopfloor?tenant_id={TENANT}", timeout=30) as response:
        return [m["machine_id"] for box in json.load(response)["boxes"] for m in box["machines"]]


failed = 0


def check(label, ok, detail):
    global failed
    failed += not ok
    print("PASS" if ok else "FAIL", label, "->", detail)


run = uuid.uuid4().hex[:8]
valid_name, invalid_name = f"E2E Valid {run}", f"E2E Invalid {run}"
unknown_name = f"E2E Unknown {run}"
second_name = f"E2E Second {run}"
test_requirement = None  # machine whose test level has to be removed again
member = {"tenant_id": TENANT, "role_id": 102, "clearance_level": 2, "skills": ["CNC"]}

try:
    status, body = post({**member, "name": valid_name})
    member_id = body.get("member", {}).get("member_id")
    check("valid POST returns 201", status == 201 and bool(member_id), f"{status} {member_id}")

    rows = db("select", valid_name)
    check("valid member is in the tenant DB", rows == [[member_id, 102, 2]], rows)

    status, body = post({**member, "name": invalid_name, "clearance_level": 9})
    check("invalid POST returns 400", status == 400 and body.get("error_code") == "invalid_crew_member", f"{status} {body.get('error_code')}")

    rows = db("select", invalid_name)
    check("invalid member is not in the tenant DB", rows == [], rows)

    status, body = post({**member, "name": unknown_name, "role_id": 999})
    check("unknown role_id returns 400", status == 400 and body.get("error_code") == "invalid_crew_member", f"{status} {body.get('error')}")

    rows = db("select", unknown_name)
    check("member with unknown role_id is not in the tenant DB", rows == [], rows)

    status, body = get_list(TENANT)
    listed = body.get("members", [])
    found = [(m["member_id"], m["role_id"]) for m in listed if m["name"] == valid_name]
    check("created member is in the GET list", status == 200 and found == [(member_id, 102)], f"{status} {found}")

    rejected = [m["name"] for m in listed if m["name"] in (invalid_name, unknown_name)]
    check("rejected members are not in the GET list", status == 200 and rejected == [], rejected)

    status, body = get_list("no-such-tenant")
    check("list of an unknown tenant returns 404", status == 404 and body.get("error_code") == "tenant_not_found", f"{status} {body.get('error_code')}")

    status, body = patch(member_id, {"clearance_level": 3})
    updated = body.get("member", {})
    check("valid PATCH returns 200", status == 200 and updated.get("clearance_level") == 3, f"{status} {updated.get('clearance_level')}")

    rows = db("select", valid_name)
    check("update is saved, role unchanged", rows == [[member_id, 102, 3]], rows)
    check("other fields are unchanged", updated.get("name") == valid_name and updated.get("skills") == ["CNC"], f"{updated.get('name')} {updated.get('skills')}")

    status, body = patch(member_id, {"clearance_level": 9})
    check("invalid PATCH returns 400", status == 400 and body.get("error_code") == "invalid_crew_member", f"{status} {body.get('error_code')}")

    rows = db("select", valid_name)
    check("invalid PATCH changed nothing", rows == [[member_id, 102, 3]], rows)

    status, body = patch("CR-UNKNOWN", {"clearance_level": 2})
    check("PATCH of an unknown member returns 404", status == 404 and body.get("error_code") == "member_not_found", f"{status} {body.get('error_code')}")

    # --- Machines: one member on several machines, several members on one machine ---
    status, body = get_list(TENANT)
    check("new member has no machines", [m["machine_ids"] for m in body["members"] if m["member_id"] == member_id] == [[]], status)

    # Only machines without crew and without a level, so real data stays as it is
    used = {i for m in body["members"] for i in m["machine_ids"]} | {r["machine_id"] for r in body["requirements"]}
    free = sorted(set(all_machine_ids()) - used)
    if len(free) < 2:
        check("two unused machines for the assignment test", False, free)
    else:
        first, second = free[:2]
        status, body = post({**member, "name": second_name, "role_id": 101})
        second_id = body["member"]["member_id"]

        def path(member, machine):
            return f"/{member}/machines/{urllib.parse.quote(machine, safe='')}"

        def machines_of(member):
            return next((m["machine_ids"] for m in get_list(TENANT)[1]["members"] if m["member_id"] == member), None)

        status, _, headers = send("OPTIONS", path(member_id, first))
        check("browsers may assign (CORS allows PUT)", "PUT" in headers.get("Access-Control-Allow-Methods", ""), status)

        results = [send("PUT", path(m, i), {"tenant_id": TENANT})[0]
                   for m, i in ((member_id, first), (member_id, second), (second_id, first))]
        check("assignments return 200", results == [200, 200, 200], results)
        check("one member is listed with two machines", machines_of(member_id) == [first, second], machines_of(member_id))
        check("a second role is listed on the same machine", machines_of(second_id) == [first], machines_of(second_id))

        status, body = patch(second_id, {"role_id": 102})
        check("same role twice on a machine returns 409", status == 409 and body.get("error_code") == "role_taken", f"{status} {body.get('error_code')}")

        test_requirement = second
        status, _, _ = send("PUT", f"/machines/{urllib.parse.quote(second, safe='')}/requirement",
                            {"tenant_id": TENANT, "min_clearance_level": 3})
        level = [r["min_clearance_level"] for r in get_list(TENANT)[1]["requirements"] if r["machine_id"] == second]
        check("required level is listed", status == 200 and level == [3], f"{status} {level}")

        status, body, _ = send("PUT", path(second_id, second), {"tenant_id": TENANT})
        check("too low clearance returns 409", status == 409 and body.get("error_code") == "clearance_too_low", f"{status} {body.get('error_code')}")

        status, _, _ = send("DELETE", f"{path(member_id, first)}?tenant_id={TENANT}")
        check("unassign removes only this machine", status == 204 and machines_of(member_id) == [second], f"{status} {machines_of(member_id)}")

    status, body = delete(member_id)
    check("DELETE returns 204", status == 204, status)

    status, body = get_list(TENANT)
    still_listed = [m for m in body.get("members", []) if m["member_id"] == member_id]
    check("deleted member is not in the GET list", status == 200 and still_listed == [], still_listed)

    rows = db("archived", valid_name)
    check("row is kept and marked as archived", rows == [True], rows)

    status, body = delete(member_id)
    check("second DELETE returns 404", status == 404 and body.get("error_code") == "member_not_found", f"{status} {body.get('error_code')}")

    status, body = patch(member_id, {"clearance_level": 2})
    check("PATCH of a deleted member returns 404", status == 404 and body.get("error_code") == "member_not_found", f"{status} {body.get('error_code')}")
finally:
    db("delete", valid_name)  # leave no test data behind
    db("delete", invalid_name)
    db("delete", unknown_name)
    db("delete", second_name)
    if test_requirement:
        db("delete_requirement", test_requirement)

sys.exit(1 if failed else 0)
