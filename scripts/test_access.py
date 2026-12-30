"""
Test of the server lock: every customer sees and changes only the own shopfloor and crew, nobody anything without a
login, and the gateway serves only connector boxes. Started by test_access.sh, never against the running uretOS.
"""
import http.client
import json
import os
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

import requests

URL, GATEWAY = os.environ["URETOS_URL"], os.environ["GATEWAY_URL"]
NAME = os.environ["TEST_NAME"]
ORIGIN = os.environ.get("TEST_ORIGIN", "http://shell.test")
PASSWORD = "geheim-Root-1"
failures = 0


def check(ok, title, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {title}" + ("" if ok else f"  -> {detail}"), flush=True)


class Client:
    """A browser with its cookies."""

    def __init__(self):
        self.cookies = {}

    def headers(self, extra):
        cookie = {"Cookie": "; ".join(f"{n}={v}" for n, v in self.cookies.items())} if self.cookies else {}
        return {"Origin": ORIGIN, **cookie, **extra}

    def send(self, method, path, body=None, **headers):
        response = requests.request(method, f"{URL}/api/v1{path}", json=body, headers=self.headers(headers), timeout=60)
        self.cookies.update({c.name: c.value for c in response.cookies})
        return response

    def call(self, method, path, body=None, **headers):
        response = self.send(method, path, body, **headers)
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {}

    def stream(self, seconds, events):
        """Collects what arrives and returns when the server ends the stream."""
        with requests.get(f"{URL}/api/v1/shopfloor/stream", headers=self.headers({}), stream=True, timeout=seconds) as r:
            events.append(("status", r.status_code))
            for line in r.iter_lines():
                if line.startswith(b"data:"):
                    events.append(json.loads(line[5:]))
        events.append(("ended", time.time()))


def box(method, path, body=None):
    response = requests.request(method, f"{GATEWAY}{path}", json=body, timeout=60)
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, {}


def names(overview):
    return sorted(m["name"] for b in overview.get("boxes", []) for m in b["machines"])


for _ in range(30):
    try:
        if Client().call("GET", "/auth/healthz")[0] == 200 and box("GET", "/healthz")[0] == 200:
            break
    except requests.ConnectionError:
        pass
    time.sleep(1)
subprocess.run(["docker", "exec", "-i", os.environ["AUTH_CONTAINER"], "python", "create_super_admin.py"],
               input=f"root@uretos.de\nRoot\n{PASSWORD}\n{PASSWORD}\n", text=True, capture_output=True, check=True)
root = Client()
root.call("POST", "/auth/system/login", {"email": "root@uretos.de", "password": PASSWORD})
people = {}
for i, tenant in enumerate(("firma-a", "firma-b"), 1):
    key = root.call("POST", f"/admin/tenants/{tenant}/licence", {"max_workplaces": 5})[1]["activation_key"]
    people[tenant] = Client()
    people[tenant].call("POST", "/auth/activate", {"key": key, "name": "PC"})
    people[tenant].call("POST", "/auth/first-admin", {"email": f"x@{tenant}.de", "name": "X", "password": "geheim-Anna-1"})
    root.call("POST", "/admin/connector-boxes", {"tenant_id": tenant, "hardware_id": f"box-{tenant}", "mac_address": f"AA:BB:CC:DD:EE:0{i}"})
root.call("POST", "/admin/connector-boxes", {"tenant_id": "firma-a", "hardware_id": "box-a2", "mac_address": "AA:BB:CC:DD:EE:09"})
a, b, anybody = people["firma-a"], people["firma-b"], Client()


def section(title):
    """The tokens are valid for only one minute here, so that the test can wait for the end of one."""
    for client in (root, a, b):
        client.call("POST", "/auth/refresh")
    print(f"--- {title}", flush=True)


section("connector boxes work without a login")
for tenant in people:
    check(box("POST", "/v1/connector-boxes/handshake", {"hardware_id": f"box-{tenant}"})[0] == 403, f"box of {tenant} is not paired yet")
    check(box("POST", "/v1/connector-boxes/pair", {"hardware_id": f"box-{tenant}"})[0] == 200, "it pairs itself")
status, answer = box("POST", "/v1/connector-boxes/handshake", {"hardware_id": "box-firma-a"})
check(status == 200 and answer["tenant_id"] == "firma-a" and answer["paired_boxes"] == 1, "handshake counts only paired boxes of the own customer", answer)
box("POST", "/v1/connector-boxes/pair", {"hardware_id": "box-a2"})
answer = box("POST", "/v1/connector-boxes/handshake", {"hardware_id": "box-firma-a"})[1]
check(answer["paired_boxes"] == 2 and "box-a2" not in json.dumps(answer), "a second box is counted, not named", answer)
ids = {}
for tenant, machine in (("firma-a", "LATHE-A"), ("firma-b", "MILL-B")):
    status, answer = box("POST", "/v1/connector-boxes/autoscan", {"hardware_id": f"box-{tenant}", "machines": [
        {"machine_id": machine, "name": machine, "endpoint_url": "opc.tcp://10.0.0.1:4840"}]})
    ids[tenant] = answer["machines"][0]["machine_id"] if status == 200 else None
    check(status == 200, f"box of {tenant} registers its machine", answer)
check(box("POST", "/v1/connector-boxes/status", {"hardware_id": "box-firma-a", "status": "connected"})[0] == 200, "a box may send a heartbeat")

section("the gateway serves only boxes")
for method, path, body in (("GET", "/v1/tenants", None), ("POST", "/v1/tenants", {"tenant_id": "firma-x"}),
                           ("GET", "/v1/connector-boxes", None), ("POST", "/v1/connector-boxes", {"tenant_id": "firma-a", "hardware_id": "x", "mac_address": "y"}),
                           ("GET", "/v1/machines?tenant_id=firma-a", None), ("GET", "/v1/connector-boxes/status", None),
                           ("GET", "/v1/connector-boxes/active-scan", None)):
    status = box(method, path, body)[0]
    check(status in (404, 405), f"closed: {method} {path}", status)

section("nothing without a login")
forged = {"X-Uretos-Tenant": "firma-a", "X-Uretos-User": "US-1", "X-Uretos-Role": "admin", "X-Uretos-Expires": "9999999999"}
reads = ["/shopfloor", "/shopfloor/stream", "/shopfloor/lov?lov_type=crew_role", f"/shopfloor/machines/{ids['firma-a']}/telemetry",
         f"/shopfloor/machines/{ids['firma-a']}/status", "/crew"]
writes = [("POST", "/crew", {"name": "Eve", "role_id": 102, "clearance_level": 2}), ("PATCH", "/crew/CR-1", {"name": "Eve"}), ("DELETE", "/crew/CR-1", None),
          ("PUT", f"/crew/CR-1/machines/{ids['firma-a']}", None), ("PUT", f"/crew/machines/{ids['firma-a']}/requirement", {"min_clearance_level": 1})]
for method, path, body in [("GET", p, None) for p in reads] + writes:
    joined = path + ("&" if "?" in path else "?") + "tenant_id=firma-a"
    got = [anybody.call(method, p, body, **h) for p, h in ((path, {}), (joined, {}), (path, forged))]
    check([g[0] for g in got] == [401] * 3 and got[0][1].get("error_code") == "token_expired", f"{method} {path}", got)
check(anybody.call("GET", "/shopfloor", Cookie="uretos_token=eyJhbGciOiJub25lIn0.eyJ0ZW5hbnQiOiJmaXJtYS1hIn0.")[0] == 401, "an unsigned token is worth nothing")
check(root.call("GET", "/shopfloor")[0] == root.call("GET", "/crew")[0] == 403, "the super_admin belongs to no customer")

section("everybody sees the own customer")
for client, tenant, machine in ((a, "firma-a", "LATHE-A"), (b, "firma-b", "MILL-B")):
    status, overview = client.call("GET", "/shopfloor")
    check(status == 200 and overview["tenant_id"] == tenant and names(overview) == [machine], f"{tenant} sees its machine", overview)
    check(all(f"box-{tenant}" in x["hardware_id"] or x["hardware_id"] == "box-a2" for x in overview["boxes"]), "and only its boxes")
check(next(x for x in a.call("GET", "/shopfloor")[1]["boxes"] if x["hardware_id"] == "box-firma-a")["activity"] == "connected", "the heartbeat arrives in the overview")
check(names(a.call("GET", "/shopfloor?tenant_id=firma-b")[1]) == ["LATHE-A"], "tenant_id in the address changes nothing")
check(names(a.call("GET", "/shopfloor", **{**forged, "X-Uretos-Tenant": "firma-b"})[1]) == ["LATHE-A"], "nor does a made-up header")
check(names(a.call("GET", "/shopfloor", **{"X_Uretos_Tenant": "firma-b"})[1]) == ["LATHE-A"], "nor one with underscores")
check(names(a.call("GET", "/crew", **{"X_Uretos_Tenant": "firma-b"})[1]) == [], "not in the crew service either")
for kind in ("telemetry", "status"):
    status, answer = a.call("GET", f"/shopfloor/machines/{ids['firma-b']}/{kind}?tenant_id=firma-b")
    check(status == 200 and answer["history"] == [{"customer": "firma-a"}], f"{kind} is looked up only in the own database", answer)
check(len(a.call("GET", "/shopfloor/lov?lov_type=crew_role&lang=de")[1].get("items", [])) == 22, "value lists work")

section("crew")
status, answer = a.call("POST", "/crew", {"name": "Anna", "role_id": 102, "clearance_level": 2})
anna = answer.get("member", {}).get("member_id")
check(status == 201, "firma-a creates a member", answer)
check(b.call("GET", "/crew")[1]["members"] == [], "firma-b does not see it")
check(a.call("POST", "/crew", {"name": "Eve", "role_id": 102, "clearance_level": 2, "tenant_id": "firma-b"})[0] == 400, "a customer in the data is refused")
check(b.call("PATCH", f"/crew/{anna}", {"name": "Eve"})[0] == b.call("DELETE", f"/crew/{anna}")[0] == 404, "firma-b cannot change or delete it")
check(b.call("PUT", f"/crew/{anna}/machines/{ids['firma-a']}")[0] == 404, "nor assign it")
check(a.call("PUT", f"/crew/{anna}/machines/{ids['firma-a']}")[0] == 200, "firma-a assigns it")
check(a.call("PUT", f"/crew/machines/{ids['firma-a']}/requirement", {"min_clearance_level": 2})[0] == 200, "sets the level")
check(a.call("DELETE", f"/crew/{anna}/machines/{ids['firma-a']}")[0] == 204, "and removes it from the machine")
check([m["name"] for m in a.call("GET", "/crew")[1]["members"]] == ["Anna"], "nothing else changed")

section("browsers")
paths = ("/shopfloor", "/crew")
preflight = {"Access-Control-Request-Method": "PATCH", "Access-Control-Request-Headers": "content-type,x-expected-tenant"}
for path in paths:
    r = anybody.send("OPTIONS", path, **preflight)
    check(r.status_code == 200 and r.headers.get("Access-Control-Allow-Origin") == ORIGIN and "PATCH" in r.headers["Access-Control-Allow-Methods"]
          and "X-Expected-Tenant" in r.headers["Access-Control-Allow-Headers"], f"{path}: preflight of our modules is allowed", dict(r.headers))
    r = anybody.send("OPTIONS", path, **{**preflight, "Origin": "http://evil.test"})
    check("Access-Control-Allow-Origin" not in r.headers, "that of another website is not")
    for client, status in ((a, 200), (anybody, 401)):
        raw = http.client.HTTPConnection(urlsplit(URL).netloc, timeout=30)  # requests would join doubled headers
        raw.request("GET", f"/api/v1{path}", headers=client.headers({}))
        r = raw.getresponse()
        got = r.headers.get_all("Access-Control-Allow-Origin"), r.headers.get_all("Access-Control-Allow-Credentials")
        check(r.status == status and got == ([ORIGIN], ["true"]), f"the module may read the answer {status}", (r.status, got))
    check("Access-Control-Allow-Origin" not in a.send("GET", path, Origin="http://evil.test").headers, "another website may not")
check(a.call("POST", "/crew", {"name": "Eve", "role_id": 102, "clearance_level": 2}, Origin="http://evil.test")[0] == 403, "another website cannot write with the login")
check(a.call("GET", "/shopfloor", **{"X-Expected-Tenant": "firma-a"})[0] == 200, "a window of firma-a gets its data")
status, answer = b.call("GET", "/shopfloor", **{"X-Expected-Tenant": "firma-a"})
check((status, answer.get("error_code")) == (409, "other_customer"), "after a login of firma-b it does not get theirs", answer)

section("live stream")
started, seen_a, seen_b = time.time(), [], []
listeners = [threading.Thread(target=c.stream, args=(90, seen)) for c, seen in ((a, seen_a), (b, seen_b))]
for listener in listeners:
    listener.start()
time.sleep(3)
check(seen_a[:2] == [("status", 200), {"status": "connected", "tenant_id": "firma-a"}], "opens for the logged-in customer", seen_a[:2])
box("POST", "/v1/telemetry", {"box_id": "box-firma-a", "machine_id": ids["firma-a"], "telemetry": {"temperature": 41.5, "status": "ok"}})
box("PATCH", f"/v1/machines/{ids['firma-a']}/status", {"tenant_id": "firma-a", "status": "warning"})
a.call("PATCH", f"/crew/{anna}", {"clearance_level": 3})
time.sleep(2)
check([e["type"] for e in seen_a[2:] if "type" in e] == ["telemetry_update", "status_update", "crew_event"], "firma-a sees measurements, status and crew live", seen_a)
check(not [e for e in seen_b if isinstance(e, dict) and "type" in e], "firma-b sees none of it", seen_b)
a.call("POST", "/auth/logout")
for listener in listeners:
    listener.join(100)
lasted = seen_a[-1][1] - started if seen_a[-1][0] == "ended" else None
check(lasted is not None and 50 <= lasted <= 65, "the stream ends with the token (1 minute here)", lasted)
again = []
a.stream(10, again)
check(again[0] == ("status", 401), "and does not open again after the logout", again)
check(a.call("GET", "/shopfloor")[0] == 401, "no data after the logout either")

section("when auth-api is down, everything stays closed")
subprocess.run(["docker", "stop", "-t", "1", os.environ["AUTH_CONTAINER"]], capture_output=True, check=True)
got = [b.call("GET", p)[0] for p in paths]
check(all(s >= 500 for s in got), "no data", got)
subprocess.run(["docker", "start", os.environ["AUTH_CONTAINER"]], capture_output=True, check=True)

print(f"\n{'OK' if not failures else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
