"""
Test of the login: activation, first admin, login, JWT, blocking, and attempts to get in without
permission. Acts like a browser with cookies. Started by test_login.sh, never against the running uretOS.
"""
import http.client
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie

import jwt

import bus
import passwords
from activation_key import generate_key, hash_key, normalize_key
from tokens import hash_secret

HOST, KEY = os.environ["AUTH_HOST"], os.environ["AUTH_JWT_SECRET"]
SHELL = "http://shell.test"
failures = 0


def check(ok, title, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {title}" + ("" if ok else f"  -> {detail}"), flush=True)


class Browser:
    addresses = 0

    def __init__(self, ip=None):
        Browser.addresses += 1
        self.cookies, self.flags, self.ip = {}, {}, ip or f"198.51.100.{Browser.addresses}"

    def call(self, method, path, body=None, origin=SHELL, raw=None):
        connection = http.client.HTTPConnection(HOST, 8080, timeout=30)
        headers = {"Content-Type": "application/json", "X-Forwarded-For": self.ip, "User-Agent": "Testbrowser"}
        if origin:
            headers["Origin"] = origin
        # A browser sends a cookie only to its path.
        sent = {n: v for n, v in self.cookies.items() if f"/api/v1/auth{path}".startswith(self.flags.get(n, {"path": "/"})["path"])}
        if sent:
            headers["Cookie"] = "; ".join(f"{n}={v}" for n, v in sent.items())
        connection.request(method, f"/api/v1/auth{path}", raw if raw is not None else body and json.dumps(body), headers)
        response = connection.getresponse()
        self.headers = response.headers
        for line in response.headers.get_all("Set-Cookie") or []:
            for name, morsel in SimpleCookie(line).items():
                self.flags[name] = morsel
                if morsel["max-age"] == "0":
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = morsel.value
        text = response.read().decode()
        connection.close()
        try:
            return response.status, json.loads(text)
        except ValueError:
            return response.status, {"text": text}

    def get(self, path, **more):
        return self.call("GET", path, **more)

    def post(self, path, more=None, /, **body):
        return self.call("POST", path, body, **(more or {}))

    def login(self, email, password):
        return self.post("/login", email=email, password=password)


def code(answer):
    return answer[0], answer[1].get("error_code")


def command(kind, tenant, success, failure, /, **data):
    return bus.command(f"uretos.{kind}", tenant, data, f"uretos.{success}", f"uretos.{failure}")


def user_command(action, success, failure, /, **data):
    return command(f"user.command.{action}", "firma-a", f"user.event.{success}", f"user.event.{failure}", **data)


def licence(tenant, workplaces):
    key = generate_key()
    command("licence.command.issue", tenant, "licence.event.issued", "licence.event.issue_failed",
            key_hash=hash_key(normalize_key(key)), max_workplaces=workplaces)
    return key


def activated(key, name="PC"):
    browser = Browser()
    status, answer = browser.post("/activate", key=key, name=name)
    assert status == 201, answer
    return browser


for _ in range(20):
    try:
        if Browser().get("/healthz")[0] == 200:
            break
    except OSError:
        time.sleep(1)
key_a, key_b = licence("firma-a", 20), licence("firma-b", 5)
PASSWORD, BEN_FIRST, BEN_OWN = "geheim-Anna-1", "geheim-start-1", "geheim-Ben-22"

print("--- new PC")
pc = Browser()
check(pc.get("/workplace") == (200, {"activated": False}), "a new PC is not activated")
check(code(pc.login("anna@firma-a.de", PASSWORD)) == (403, "workplace_not_activated"), "no login without activation")
check(code(pc.post("/first-admin", email="x@firma-a.de", name="X", password=PASSWORD)) == (403, "workplace_not_activated"), "no first admin without activation")
wrong = key_a[:-1] + ("A" if key_a[-1] != "A" else "B")
check(code(pc.post("/activate", key=wrong, name="Office")) == (400, "mistyped_key"), "typing mistake in the key gets its own message")
check(code(pc.post("/activate", key=generate_key(), name="Office")) == (403, "unknown_key"), "unknown key is refused")
status, answer = pc.post("/activate", key=key_a.lower().replace("-", " "), name="Office")
check((status, answer.get("tenant_id"), answer.get("used_workplaces")) == (201, "firma-a", 1), "activated, the key tells the customer", answer)
flags = pc.flags["uretos_workplace"]
check(flags["httponly"] and flags["secure"] and flags["samesite"] == "Strict", "cookie is protected from scripts and other websites", flags.OutputString())
check(code(pc.post("/activate", key=key_a, name="Office")) == (409, "already_activated"), "a second activation uses no second place")

print("--- first admin")
status, answer = pc.get("/workplace")
check(answer.get("needs_first_admin") is True and answer["name"] == "Office", "the shell knows that the first admin is missing", answer)
for title, weak in (("short", "geheim"), ("the same character", "a" * 12), ("the e-mail", "anna@firma-a.de")):
    check(code(pc.post("/first-admin", email="anna@firma-a.de", name="Anna", password=weak)) == (400, "weak_password"), f"weak password refused: {title}")
status, answer = pc.post("/first-admin", email="Anna@firma-a.de", name="Anna", password=PASSWORD)
check(status == 201 and answer["user"]["role"] == "admin" and answer["user"]["must_change_password"] is False, "first admin created and logged in", answer)
check(code(activated(key_a).post("/first-admin", email="evil@firma-a.de", name="Evil", password=PASSWORD)) == (409, "users_exist"), "a second PC cannot create another first admin")
check(pc.get("/workplace")[1].get("needs_first_admin") is False, "from now on the shell shows the login")

print("--- session JWT")
claims = jwt.decode(pc.cookies["uretos_token"], KEY, algorithms=["HS256"], issuer="uretos")
anna = claims["sub"]
check((claims["tenant"], claims["role"], claims["exp"] - claims["iat"]) == ("firma-a", "admin", 900), "contains customer and role, valid for 15 minutes", claims)
check("firma-a.de" not in json.dumps(claims) and "secret" not in json.dumps(claims), "contains no e-mail and no secret")
check(all(pc.flags[c]["httponly"] and pc.flags[c]["secure"] and pc.flags[c]["samesite"] == "Strict" for c in ("uretos_token", "uretos_session")), "both cookies are protected")
check(pc.get("/me") == (200, {"user": {"tenant_id": "firma-a", "user_id": anna, "name": "Anna", "role": "admin", "must_change_password": False}}), "/me tells who is logged in", pc.get("/me"))
good = pc.cookies["uretos_token"]
forged = {
    "other key": jwt.encode({**claims, "role": "super_admin"}, "x" * 40, algorithm="HS256"),
    "no signature": jwt.encode({**claims, "role": "super_admin"}, None, algorithm="none"),
    "expired": jwt.encode({**claims, "exp": int(time.time()) - 1}, KEY, algorithm="HS256"),
    "other issuer": jwt.encode({**claims, "iss": "evil"}, KEY, algorithm="HS256"),
    "without end": jwt.encode({k: v for k, v in claims.items() if k != "exp"}, KEY, algorithm="HS256"),
    "changed content": good.split(".")[0] + "." + good.split(".")[1][:-2] + "AA." + good.split(".")[2],
    "nonsense": "abc", "empty": "",
}
for title, token in forged.items():
    pc.cookies["uretos_token"] = token
    check(code(pc.get("/me")) == (401, "token_expired"), f"token refused: {title}")
check(pc.post("/refresh")[0] == 200 and pc.get("/me")[0] == 200, "renewed without a new login")

print("--- normal user with a start password")
ben = user_command("create", "created", "create_failed", email="ben@firma-a.de", name="Ben", role="user",
                   password_hash=passwords.hash_password(BEN_FIRST))["user"]["user_id"]
other = activated(key_a, "Hall")
status, answer = other.login("BEN@firma-a.de ", BEN_FIRST)
check(status == 200 and answer["user"]["must_change_password"] is True, "login works on any activated PC, password must be changed", answer)
third = activated(key_a, "Third")
third.login("ben@firma-a.de", BEN_FIRST)
check(code(other.post("/password", current_password="geheim-falsch", new_password=BEN_OWN)) == (401, "wrong_credentials"), "change needs the current password")
other.login("ben@firma-a.de", BEN_FIRST)
check(code(other.post("/password", current_password=BEN_FIRST, new_password=BEN_FIRST)) == (400, "weak_password"), "the start password cannot be kept")
status, answer = other.post("/password", current_password=BEN_FIRST, new_password=BEN_OWN)
check(status == 200 and answer["user"]["must_change_password"] is False and other.post("/refresh")[0] == 200, "own password set, stays logged in", answer)
check(code(third.post("/refresh")) == (401, "not_logged_in"), "his other login has ended")
check(code(third.login("ben@firma-a.de", BEN_FIRST)) == (401, "wrong_credentials"), "the start password no longer works")
check(third.login("ben@firma-a.de", BEN_OWN)[0] == 200, "the own password works")

print("--- separation of the customers")
pc_b = activated(key_b, "B")
check(code(pc_b.login("anna@firma-a.de", PASSWORD)) == (401, "wrong_credentials"), "a user of firma-a cannot log in on a PC of firma-b")
pc_b.post("/first-admin", email="bea@firma-b.de", name="Bea", password=PASSWORD)
thief = Browser()
thief.cookies["uretos_session"] = pc.cookies["uretos_session"]
check(code(thief.post("/refresh")) == (403, "workplace_not_activated"), "a stolen session is useless on a foreign PC")
for title, cookie in (("session of firma-a", pc.cookies["uretos_session"]),
                      ("own session relabelled to firma-a", "firma-a." + pc_b.cookies["uretos_session"].split(".")[1]),
                      ("own session relabelled to system", "system." + pc_b.cookies["uretos_session"].split(".")[1])):
    spy = Browser()
    spy.cookies = {"uretos_workplace": pc_b.cookies["uretos_workplace"], "uretos_session": cookie}
    check(code(spy.post("/refresh")) == (401, "not_logged_in"), f"refused on a PC of firma-b: {title}")
mixed = Browser()
mixed.cookies = {"uretos_workplace": third.cookies["uretos_workplace"], "uretos_session": pc.cookies["uretos_session"]}
check(code(mixed.post("/refresh")) == (401, "not_logged_in"), "a session only works on the PC where it was started")

print("--- super_admin")
def create_super_admin(password, repeated):
    done = subprocess.run([sys.executable, "create_super_admin.py"], input=f"root@uretos.de\nRoot\n{password}\n{repeated}\n",
                          capture_output=True, text=True)
    return done.returncode


check(create_super_admin("kurz", "kurz") != 0 and create_super_admin(PASSWORD, PASSWORD + "x") != 0, "script refuses a weak or mistyped password")
check(create_super_admin(PASSWORD, PASSWORD) == 0, "script creates the first super_admin")
check(create_super_admin(PASSWORD, PASSWORD) != 0, "but only once")
root = Browser()
status, answer = root.post("/system/login", email="root@uretos.de", password=PASSWORD)
check(status == 200 and (answer["user"]["tenant_id"], answer["user"]["role"]) == ("system", "super_admin"), "logs in without an activated PC", answer)
check(root.post("/refresh")[0] == 200, "and can renew the session")
check(code(pc.post("/system/login", email="anna@firma-a.de", password=PASSWORD)) == (401, "wrong_credentials"), "a customer admin cannot log in there")
check(code(activated(key_a).login("root@uretos.de", PASSWORD)) == (401, "wrong_credentials"), "the super_admin has no account at a customer")

print("--- changes arrive")
user_command("update", "updated", "update_failed", user_id=ben, role="admin")
other.post("/refresh")
check(other.get("/me")[1]["user"]["role"] == "admin", "a new role arrives with the next renewal")
user_command("update", "updated", "update_failed", user_id=ben, status="blocked")
check(code(other.post("/refresh")) == (401, "not_logged_in") and not {"uretos_session", "uretos_token"} & set(other.cookies), "a blocked user is logged out")
check(code(other.login("ben@firma-a.de", BEN_OWN)) == (403, "user_blocked"), "and cannot log in")
check(code(other.login("ben@firma-a.de", "geheim-falsch")) == (401, "wrong_credentials"), "the block is only told after the right password")
used = activated(key_a, "Old PC")
used.login("anna@firma-a.de", PASSWORD)
old = [w for w in bus.query("uretos.licence.query.get", "firma-a", {"tenant_id": "firma-a"})["licence"]["workplaces"] if w["name"] == "Old PC"][0]
command("licence.command.release_workplace", "firma-a", "licence.event.workplace_released", "licence.event.release_workplace_failed", workplace_id=old["workplace_id"])
check(code(used.post("/refresh")) == (403, "workplace_not_activated"), "a released PC is logged out")
check(used.get("/workplace")[1] == {"activated": False}, "and asks for the key again")
command("licence.command.update", "firma-a", "licence.event.updated", "licence.event.update_failed", status="blocked")
check(code(pc.post("/refresh")) == (403, "licence_blocked"), "a blocked licence ends all logins")
check(code(pc.login("anna@firma-a.de", PASSWORD)) == (403, "licence_blocked"), "and nobody can log in")
check(pc_b.post("/refresh")[0] == 200, "the other customer keeps working")
command("licence.command.update", "firma-a", "licence.event.updated", "licence.event.update_failed", status="active")
check(pc.login("anna@firma-a.de", PASSWORD)[0] == 200, "unblocked, login works again")

print("--- end of a session")
short = activated(key_a, "Short")
short.login("anna@firma-a.de", PASSWORD)
place = [w for w in bus.query("uretos.licence.query.get", "firma-a", {"tenant_id": "firma-a"})["licence"]["workplaces"] if w["name"] == "Short"][0]
user_command("start_session", "session_started", "start_session_failed", user_id=anna, secret_hash=hash_secret("geheim-kurz"),
             workplace_id=place["workplace_id"], expires_at=(datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat())
short.cookies["uretos_session"] = "firma-a.geheim-kurz"
check(short.post("/refresh")[0] == 200, "a running session can be renewed")
time.sleep(2.2)
check(code(short.post("/refresh")) == (401, "not_logged_in"), "after its end it cannot")
before = pc.cookies["uretos_session"]
check(pc.post("/logout")[0] == 200 and set(pc.cookies) == {"uretos_workplace"}, "logout removes the login, the PC stays activated", set(pc.cookies))
pc.cookies["uretos_session"] = before
check(code(pc.post("/refresh")) == (401, "not_logged_in"), "a copied cookie is worthless after the logout")
check(pc.post("/logout")[0] == 200, "logging out twice is fine")

print("--- other websites")
check(code(pc.post("/login", {"origin": "http://evil.test"}, email="anna@firma-a.de", password=PASSWORD)) == (403, "origin_not_allowed"), "another website cannot use the login")
pc.get("/workplace", origin="http://evil.test")
check(pc.headers["Access-Control-Allow-Origin"] is None, "nor read anything")
pc.get("/workplace")
check((pc.headers["Access-Control-Allow-Origin"], pc.headers["Access-Control-Allow-Credentials"]) == (SHELL, "true"), "the shell can")
status, _ = pc.call("OPTIONS", "/login")
check(status == 200 and "Content-Type" in pc.headers["Access-Control-Allow-Headers"], "preflight request works")
check(pc.headers["Cache-Control"] == "no-store", "answers are not cached")
for title, raw in (("no JSON", "abc"), ("a list", "[]"), ("numbers", '{"email": 1, "password": 2}'), ("nothing", ""), ("too long", json.dumps({"email": "a" * 300, "password": "x"}))):
    check(pc.call("POST", "/login", raw=raw)[0] == 400, f"wrong input is refused: {title}")
check(pc.call("POST", "/login", raw="x" * 20000)[0] in (400, 413), "wrong input is refused: far too big")

print("--- guessing")
attacker = activated(key_a, "Attacker")
answers = [code(attacker.login("anna@firma-a.de", f"geheim-{i}")) for i in range(5)]
check(answers == [(401, "wrong_credentials")] * 5 and code(attacker.login("anna@firma-a.de", PASSWORD)) == (429, "too_many_attempts"), "after 5 wrong passwords there is a pause", answers)
check(0 < int(attacker.headers["Retry-After"]) <= 900, "the answer says how long", attacker.headers["Retry-After"])
check(pc.login("anna@firma-a.de", PASSWORD)[0] == 200, "Anna herself can still log in on her PC")
burst = activated(key_b, "Burst")
answers = []
threads = [threading.Thread(target=lambda i=i: answers.append(burst_login(i))) for i in range(15)]


def burst_login(i):
    copy = Browser(burst.ip)
    copy.cookies = dict(burst.cookies)
    return copy.login("bea@firma-b.de", f"geheim-{i}")[0]


[t.start() for t in threads]
[t.join() for t in threads]
check(answers.count(401) == 5 and answers.count(429) == 10, "15 guesses at the same moment: only 5 are checked", answers)
spread = 0
for i in range(25):
    browser = Browser()
    browser.cookies = {"uretos_workplace": pc_b.cookies["uretos_workplace"]}
    spread += browser.login("bea@firma-b.de", f"geheim-{i}")[0] == 401
check(spread <= 15, "changing the address helps only up to 20 guesses per account", spread)
robber = Browser()
answers = [code(robber.post("/activate", key=generate_key(), name="X"))[0] for _ in range(12)]
check(answers == [403] * 10 + [429] * 2, "after 10 wrong keys there is a pause", answers)
known, unknown = [], []
timer = activated(key_a, "Timer")
for i in range(5):
    for emails, times in ((f"nobody{i}@firma-a.de", unknown), ("ben@firma-a.de", known)):
        timer.ip = f"203.0.113.{i}"
        start = time.perf_counter()
        timer.login(emails, "geheim-falsch")
        times.append(time.perf_counter() - start)
known, unknown = sorted(known)[2], sorted(unknown)[2]
check(abs(known - unknown) < 0.5 * max(known, unknown), f"an unknown e-mail takes as long as a known one ({unknown * 1000:.0f} / {known * 1000:.0f} ms)")

print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
sys.exit(bool(failures))
