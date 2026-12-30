"""
Test of the admin functions: who gets through Traefik, licences, users, and the admin panel itself.
Started by test_admin.sh, never against the running uretOS.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import requests

URL = os.environ["URETOS_URL"]
PANEL = Path(__file__).parent.parent / "tools" / "admin-panel"
PASSWORD = "geheim-Root-1"
failures = 0


def check(ok, title, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {title}" + ("" if ok else f"  -> {detail}"), flush=True)


sys.path.insert(0, str(PANEL))


class Client:
    """A browser with its cookies."""

    def __init__(self):
        self.cookies = {}

    def call(self, method, path, body=None, **headers):
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{n}={v}" for n, v in self.cookies.items())
        response = requests.request(method, f"{URL}/api/v1{path}", json=body, headers=headers, timeout=30)
        self.cookies.update({c.name: c.value for c in response.cookies})
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {}


def code(answer):
    return answer[0], answer[1].get("error_code")


for _ in range(20):
    if Client().call("GET", "/auth/healthz")[0] == 200:
        break
    time.sleep(1)
subprocess.run(["docker", "exec", "-i", os.environ["AUTH_CONTAINER"], "python", "create_super_admin.py"],
               input=f"root@uretos.de\nRoot\n{PASSWORD}\n{PASSWORD}\n", text=True, capture_output=True, check=True)

print("--- who gets through")
anybody = Client()
check(code(anybody.call("GET", "/admin/licences")) == (401, "token_expired"), "nobody without a login")
forged = {"X-Uretos-Role": "super_admin", "X-Uretos-User": "US-1", "X-Uretos-Tenant": "system"}
check(code(anybody.call("GET", "/admin/licences", **forged)) == (401, "token_expired"), "nobody with headers they made up")
check(code(anybody.call("POST", "/admin/tenants/firma-a/licence", {"max_workplaces": 5}, **forged)) == (401, "token_expired"), "no changes either")
root = Client()
check(root.call("POST", "/auth/system/login", {"email": "root@uretos.de", "password": PASSWORD})[0] == 200, "super_admin logs in")
check(root.call("GET", "/admin/licences") == (200, {"licences": []}), "and gets through")
status, answer = root.call("POST", "/admin/tenants/firma-a/licence", {"max_workplaces": 5})
key_a = answer.get("activation_key", "")
check(status == 201 and re.fullmatch(r"([2-9A-HJ-NP-Z]{5}-){3}[2-9A-HJ-NP-Z]{5}", key_a) is not None, "licence created, key returned", status)
check("activation_key" not in json.dumps(root.call("GET", "/admin/licences")), "the key is not shown again")
admin = Client()
check(admin.call("POST", "/auth/activate", {"key": key_a, "name": "Office"})[0] == 201, "the key activates a PC")
admin.call("POST", "/auth/first-admin", {"email": "anna@firma-a.de", "name": "Anna", "password": "geheim-Anna-1"})
check(admin.call("GET", "/auth/me")[1]["user"]["role"] == "admin", "the customer's admin is logged in")
for method, path, body in (("GET", "/admin/licences", None), ("GET", "/admin/tenants/firma-a/users", None),
                           ("PATCH", "/admin/tenants/firma-a/licence", {"max_workplaces": 999}),
                           ("POST", "/admin/tenants/firma-a/users", {"email": "x@firma-a.de", "name": "X", "role": "admin"})):
    check(code(admin.call(method, path, body, **forged)) == (403, "not_allowed"), f"a customer's admin may not: {method} {path}")
check(code(root.call("POST", "/admin/tenants/firma-b/licence", {"max_workplaces": 5}, Origin="http://evil.test")) == (403, "origin_not_allowed"),
      "another website cannot use the login of the super_admin")
check(code(root.call("GET", "/auth/check?role=admin")) == (403, "not_allowed"), "the check compares the role exactly")

print("--- customers and connector boxes")
for who, title in ((anybody, "without a login"), (admin, "for a customer's admin")):
    refused = [who.call(m, p, b, **forged)[0] for m, p, b in (
        ("GET", "/admin/tenants", None), ("POST", "/admin/tenants", {"tenant_id": "firma-x"}),
        ("GET", "/admin/connector-boxes", None), ("POST", "/admin/connector-boxes", {"tenant_id": "firma-a"}),
        ("PATCH", "/admin/connector-boxes/x", {"blocked": True}), ("POST", "/admin/connector-boxes/x/pairing", {"mac_address": "x"}))]
    check(refused == [401 if who is anybody else 403] * 6, f"closed {title}", refused)
status, answer = root.call("GET", "/admin/tenants")
check(status == 200 and {t["tenant_id"] for t in answer["tenants"]} == {"firma-a", "firma-b"}, "super_admin sees all customers", answer)
check("postgres" not in json.dumps(answer), "without their databases")
check(root.call("POST", "/admin/tenants", {"tenant_id": "system"})[1].get("error") == "'system' is reserved.", "the reason of a failure is passed on")
box = {"tenant_id": "firma-a", "hardware_id": "box-a", "mac_address": "AA:BB:CC:DD:EE:01"}
status, answer = root.call("POST", "/admin/connector-boxes", box)
check(status == 201 and set(answer["connector_box"]) == {"box_id", "tenant_id", "hardware_id", "status"}, "box created", answer)
box_a = answer["connector_box"]["box_id"]
check(code(root.call("POST", "/admin/connector-boxes", box)) == (400, "box_not_created"), "the same box twice is refused")
check(code(root.call("POST", "/admin/connector-boxes", {**box, "tenant_id": "firma-x"})) == (400, "box_not_created"), "so is a box of an unknown customer")
check(code(root.call("POST", "/admin/connector-boxes", {"tenant_id": "firma-a"})) == (400, "invalid_request"), "and one without an ID")
check(code(root.call("POST", "/admin/connector-boxes", {**box, "hardware_id": "box-x", "mac_address": "AA:BB"})) == (400, "invalid_mac"), "and one with half a MAC address")
check(code(root.call("PATCH", "/admin/connector-boxes/nonsense", {"blocked": True})) == (404, "box_not_found"), "an unknown box cannot be blocked")
check(code(root.call("PATCH", f"/admin/connector-boxes/{box_a}", {"blocked": "yes"})) == (400, "invalid_request"), "only true or false")
check(code(root.call("PATCH", f"/admin/connector-boxes/{box_a}", {"tenant_id": "firma-b"})) == (400, "invalid_request"), "a box cannot be moved to another customer")
check(code(root.call("POST", f"/admin/connector-boxes/{box_a}/pairing", {"mac_address": "nonsense"})) == (400, "invalid_mac"), "pairing needs a MAC address")


def operator(*command):
    done = subprocess.run(["docker", "exec", os.environ["TEST_NAME"] + "-admin", "python", "operator_cli.py", *command],
                          capture_output=True, text=True)
    return done.returncode, done.stdout or done.stderr


check(json.loads(operator("boxes", "firma-a")[1])[0]["hardware_id"] == "box-a" and operator("boxes", "firma-b")[1].strip() == "[]", "command line lists the boxes of a customer")
check(operator("create-box", "firma-a", "box-a", "AA:BB:CC:DD:EE:01")[0] == 1 and operator("nonsense")[0] == 1, "and fails with an exit code")

print("--- users and wrong input")
status, answer = root.call("POST", "/admin/tenants/firma-a/users", {"email": "ben@firma-a.de", "name": "Ben", "role": "user"})
start, ben = answer.get("start_password", ""), answer.get("user", {}).get("user_id")
check(status == 201 and len(start) == 14, "user created with a start password", status)
worker = Client()
worker.cookies = {"uretos_workplace": admin.cookies["uretos_workplace"]}
check(worker.call("POST", "/auth/login", {"email": "ben@firma-a.de", "password": start})[1]["user"]["must_change_password"] is True, "the start password works for the login")
check(code(worker.call("GET", "/auth/check")) == (403, "password_change_required"), "but nothing else works before it is changed")
worker.call("POST", "/auth/password", {"current_password": start, "new_password": "geheim-Ben-22"})
check(worker.call("GET", "/auth/check")[0] == 204, "after the change it does")
for title, answer, expected in (
    ("unknown customer", root.call("POST", "/admin/tenants/firma-x/licence", {"max_workplaces": 5}), (404, "tenant_not_found")),
    ("users of an unknown customer", root.call("GET", "/admin/tenants/firma-x/users"), (404, "tenant_not_found")),
    ("second licence", root.call("POST", "/admin/tenants/firma-a/licence", {"max_workplaces": 5}), (409, "licence_exists")),
    ("0 workplaces", root.call("PATCH", "/admin/tenants/firma-a/licence", {"max_workplaces": 0}), (400, "invalid_licence")),
    ("own key", root.call("POST", "/admin/tenants/firma-b/licence", {"max_workplaces": 5, "key_hash": "a" * 64}), (400, "invalid_licence")),
    ("own password hash", root.call("POST", "/admin/tenants/firma-a/users", {"email": "y@firma-a.de", "name": "Y", "role": "user", "password_hash": "x"}), (400, "invalid_user")),
    ("super_admin at a customer", root.call("POST", "/admin/tenants/firma-a/users", {"email": "y@firma-a.de", "name": "Y", "role": "super_admin"}), (400, "invalid_user")),
    ("last admin", root.call("DELETE", f"/admin/tenants/firma-a/users/{admin.call('GET', '/auth/me')[1]['user']['user_id']}"), (409, "last_admin")),
):
    check(code(answer) == expected, f"refused: {title}", answer)

print("--- admin panel")
os.environ["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
from streamlit.testing.v1 import AppTest

panel = AppTest.from_file(str(PANEL / "app.py"), default_timeout=60).run()


def texts():
    return " | ".join(str(e.value) for kind in ("title", "subheader", "success", "error", "info", "warning", "caption", "markdown", "text", "code") for e in getattr(panel, kind))


def go(section, customer=None):
    panel.segmented_control(key="section").set_value(section).run()
    if customer:
        panel.selectbox(key="customer").select(customer).run()


def submit(label):
    next(b for b in panel.button if b.label == label).click().run()


check(not panel.exception and [t.label for t in panel.text_input] == ["E-mail", "Password"], "shows the login first", texts())
panel.text_input(key="login_email").input("root@uretos.de")
panel.text_input(key="login_password").input("geheim-falsch")
submit("Log in")
check("E-mail or password is wrong." in texts(), "wrong password gives a clear message", texts())
panel.text_input(key="login_email").input("root@uretos.de")
panel.text_input(key="login_password").input(PASSWORD)
submit("Log in")
check(not panel.exception and "New customer" in texts(), "logged in", texts())
panel.text_input(key="new_customer").input("firma-c")
submit("Create customer")
check("Customer firma-c created" in texts() and len(panel.dataframe[0].value) == 3, "customer created", texts())
go("Licences", "firma-b")
panel.number_input(key="new_workplaces").set_value(3)
submit("Create licence and key")
key_b = panel.code[0].value if panel.code else ""
check(not panel.exception and "Activation key for firma-b" in texts() and len(key_b) == 23, "licence created, key is shown", texts())
check([m.value for m in panel.metric][:2] == ["0 of 3", "Active"], "0 of 3 workplaces in use", [m.value for m in panel.metric])
go("Customers")
check(panel.code and panel.code[0].value == key_b, "the key stays visible until it is confirmed")
panel.button(key="secret_saved").click().run()
check(not panel.code, "then it is gone")
pc = Client()
check(pc.call("POST", "/auth/activate", {"key": key_b, "name": "Hall PC"})[0] == 201, "this key activates a PC")
go("Licences", "firma-b")
check(panel.metric[0].value == "1 of 3" and "Hall PC" in texts(), "the PC appears in the panel", texts())
panel.button(key="replace_key").click().run()
new_key = panel.code[0].value if panel.code else ""
check(len(new_key) == 23 and new_key != key_b and code(Client().call("POST", "/auth/activate", {"key": key_b, "name": "X"})) == (403, "unknown_key"), "key replaced, the old one is dead")
panel.button(key="secret_saved").click().run()
panel.button(key="block_licence").click().run()
check(panel.metric[1].value == "Blocked" and pc.call("GET", "/auth/workplace")[1]["licence_status"] == "blocked", "licence blocked", texts())
panel.button(key="unblock_licence").click().run()
check(panel.metric[1].value == "Active", "and active again")
next(b for b in panel.button if b.label == "Release now").click().run()
check(panel.metric[0].value == "0 of 3" and pc.call("GET", "/auth/workplace")[1] == {"activated": False}, "PC released", texts())
panel.number_input(key="workplaces_firma-b").set_value(8)
submit("Save")
check(panel.metric[0].value == "0 of 8", "more workplaces", texts())

go("Users", "firma-a")
check(set(panel.dataframe[0].value["Name"]) == {"Anna", "Ben"}, "shows the users of the customer")
panel.text_input(key="new_name").input("Cem")
panel.text_input(key="new_email").input("cem@firma-a.de")
submit("Create user")
check("Start password for Cem" in texts() and len(panel.code[0].value) == 14, "user created, start password is shown", texts())
panel.button(key="secret_saved").click().run()
panel.text_input(key="new_name").input("Cem 2")
panel.text_input(key="new_email").input("cem@firma-a.de")
submit("Create user")
check("A user with this e-mail already exists." in texts() and not panel.code, "same e-mail gives a clear message", texts())
panel.selectbox(key="user_firma-a").select(ben).run()
panel.button(key="block_user").click().run()
check("Ben is blocked." in texts() and code(worker.call("POST", "/auth/refresh")) == (401, "not_logged_in"), "user blocked and logged out", texts())
panel.selectbox(key="user_firma-a").select(ben).run()
panel.button(key="unblock_user").click().run()
panel.selectbox(key="user_firma-a").select(ben).run()
panel.button(key="reset_password").click().run()
check("Start password for Ben" in texts(), "new start password", texts())
panel.button(key="secret_saved").click().run()
panel.selectbox(key="user_firma-a").select(ben).run()
panel.button(key="delete_user").click().run()
check(set(panel.dataframe[0].value["Name"]) == {"Anna", "Cem"}, "user deleted", texts())
go("Users", "firma-b")
panel.text_input(key="new_name").input("Dora")
panel.text_input(key="new_email").input("dora@firma-b.de")
submit("Create user")
check(list(panel.dataframe[0].value["Role"]) == ["Admin"], "the first user of a customer is an admin", texts())
panel.button(key="secret_saved").click().run()
go("Connector boxes", "firma-c")
next(b for b in panel.button if b.label == "Suggest").click().run()
panel.text_input(key="mac_address").input("AA:BB:CC:DD:EE:99")
submit("Create connector box")
check("pairs itself" in texts() and any(i.startswith("firma-c-") for i in panel.dataframe[0].value["Hardware ID"]), "connector box created", texts())
check(list(panel.dataframe[0].value["Status"]).count("Waiting for first start") == 2, "and waits for its first start", texts())
box_c = next(s for s in panel.selectbox if s.label == "Connector box").value
panel.button(key="block_box").click().run()
check("is blocked." in texts() and "Blocked" in list(panel.dataframe[0].value["Status"]), "box blocked", texts())
panel.button(key="unblock_box").click().run()
check("is active again." in texts() and "Blocked" not in list(panel.dataframe[0].value["Status"]), "and unblocked", texts())
panel.text_input(key=f"mac_{box_c}").input("aa-bb-cc-dd-ee-01")
submit("Allow pairing")
check("Another box already has this MAC address." in texts(), "a MAC address of another box is refused", texts())
panel.text_input(key=f"mac_{box_c}").input("aa-bb-cc-dd-ee-98")
submit("Allow pairing")
check("can pair again." in texts() and "AA:BB:CC:DD:EE:98" in list(panel.dataframe[0].value["MAC address"]), "a replaced box may pair again", texts())

print("--- end of the login")
client = panel.session_state["client"]
for cookie in client._session.cookies:
    if cookie.name == "uretos_token":
        cookie.value = "expired"
go("Licences", "firma-b")
check(not panel.exception and panel.metric[0].value == "0 of 8", "an expired JWT is renewed without notice", texts())
root_session = client._session.cookies
requests.post(f"{URL}/api/v1/auth/logout", headers={"Cookie": "; ".join(f"{c.name}={c.value}" for c in root_session)}, timeout=30)
for cookie in root_session:
    if cookie.name == "uretos_token":
        cookie.value = "expired"
go("Users")
check(not panel.exception and "Your login has ended" in texts() and [t.label for t in panel.text_input] == ["E-mail", "Password"], "an ended session leads back to the login", texts())
panel.text_input(key="login_email").input("root@uretos.de")
panel.text_input(key="login_password").input(PASSWORD)
submit("Log in")
panel.button(key="logout").click().run()
check(not panel.exception and [t.label for t in panel.text_input] == ["E-mail", "Password"], "log out", texts())

print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
sys.stdout.flush()
os._exit(bool(failures))
