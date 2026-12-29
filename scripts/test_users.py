"""
Test of the users backend through real RabbitMQ messages: roles, separation of the customers,
passwords, blocking and deleting. Started by test_users.sh, never against the running uretOS.
"""
import json
import os
import sys
import threading
import time
import uuid

import pika
from sqlalchemy import create_engine, text

from cloudevents import build_envelope

URL, EXCHANGE = pika.URLParameters(os.environ["RABBITMQ_URL"]), "uretos.events"
HASH = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHRzYWx0$" + "A" * 43
HASH_2 = HASH[:-1] + "B"
failures = 0


def check(ok, title, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {title}" + ("" if ok else f"  -> {detail}"), flush=True)


def envelope(kind, tenant, data, messagetype, correlation_id):
    return build_envelope(kind, "uretos/tests/users", data, tenant, messagetype, correlation_id)


def command(action, tenant, _raw=None, /, **data):
    """Sends a command and returns its result event: (short event name, event data)."""
    connection = pika.BlockingConnection(URL)
    channel = connection.channel()
    queue = channel.queue_declare("", exclusive=True).method.queue
    channel.queue_bind(queue, EXCHANGE, "uretos.user.event.#")
    correlation_id = str(uuid.uuid4())
    message = envelope(f"uretos.user.command.{action}", tenant, data, "command", correlation_id)
    if _raw:
        _raw(message)
    channel.basic_publish(EXCHANGE, f"uretos.user.command.{action}", json.dumps(message).encode())
    result = (None, None)
    for _method, _properties, body in channel.consume(queue, auto_ack=True, inactivity_timeout=5):
        if body is None:
            break
        event = json.loads(body)
        if event["correlationid"] == correlation_id:
            result = (event["type"].removeprefix("uretos.user.event."), event["data"])
            break
    connection.close()
    return result


def query(name, tenant, **data):
    connection = pika.BlockingConnection(URL)
    channel = connection.channel()
    kind = f"uretos.user.query.{name}"
    message = envelope(kind, tenant, {"tenant_id": tenant, **data}, "query", str(uuid.uuid4()))
    got = []
    # The consumer must exist before the request is sent.
    channel.basic_consume("amq.rabbitmq.reply-to", lambda *a: got.append(json.loads(a[3])), auto_ack=True)
    channel.basic_publish(EXCHANGE, kind, json.dumps(message).encode(),
                          pika.BasicProperties(reply_to="amq.rabbitmq.reply-to"))
    end = time.monotonic() + 5
    while not got and time.monotonic() < end:
        connection.process_data_events(time_limit=0.2)
    connection.close()
    return got[0]["data"] if got else None


def rows(database, sql):
    engine = create_engine(f"{os.environ['TEST_DB']}/{database}")
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(sql))]


def new(tenant, email, role, name="Test Person", password_hash=HASH, **more):
    return command("create", tenant, email=email, name=name, role=role, password_hash=password_hash, **more)


print("--- nobody there yet")
check(query("list", "firma-a") == {"users": []}, "a customer without users gives an empty list")
check(query("credentials", "firma-a", email="x@a.de") == {"user": None}, "unknown e-mail gives no user")

print("--- creating")
event, data = new("firma-a", "  Anna@Firma-A.de ", "admin", "Anna")
anna = (data or {}).get("user") or {}
check(event == "created" and anna.get("email") == "anna@firma-a.de", "admin created, e-mail in lower case", (event, data))
check(anna.get("must_change_password") is True and anna.get("status") == "active", "first password must be changed", anna)
check("password_hash" not in json.dumps(data) and "argon2" not in json.dumps(data), "result event has no hash", data)
event, data = new("firma-a", "ben@firma-a.de", "user", "Ben")
ben = data["user"]
check(event == "created" and ben["role"] == "user", "normal user created", data)
event, data = new("firma-a", "ANNA@firma-a.de", "user")
check((event, data.get("error_code")) == ("create_failed", "email_taken"), "same e-mail twice is refused", data)
event, data = new("firma-b", "anna@firma-a.de", "admin", "Anna B")
anna_b = data.get("user") or {}
check(event == "created", "same e-mail at another customer is fine", data)

print("--- super_admin")
event, data = new("firma-a", "evil@a.de", "super_admin")
check((event, data.get("error_code")) == ("create_failed", "invalid_user"), "no super_admin inside a customer", data)
event, data = new("system", "x@uretos.de", "admin")
check((event, data.get("error_code")) == ("create_failed", "invalid_user"), "no customer role in the system database", data)
event, data = new("system", "root@uretos.de", "super_admin", "Root")
root = data.get("user") or {}
check(event == "created", "super_admin created", data)
check(rows("system_db", "SELECT email FROM system_users") == [("root@uretos.de",)], "super_admin is in the system database")
check(rows("system_db", "SELECT to_regclass('users')") == [(None,)], "no customer users in the system database")
check(rows("firma_a", "SELECT to_regclass('system_users')") == [(None,)], "no super_admin table at the customer")
for database, table, role in (("firma_a", "users", "super_admin"), ("system_db", "system_users", "admin")):
    try:
        rows(database, f"INSERT INTO {table} (user_id, {'tenant_id, ' if table == 'users' else ''}email, name, role, password_hash) "
                       f"VALUES ('X', {chr(39) + 'firma-a' + chr(39) + ', ' if table == 'users' else ''}'x@x.de', 'x', '{role}', 'x') RETURNING 1")
        check(False, f"{database} itself refuses the role {role}", "insert worked")
    except Exception as e:
        check("role" in str(e.orig), f"{database} itself refuses the role {role}", str(e.orig))

print("--- separation of the customers")
check([u["email"] for u in query("list", "firma-b")["users"]] == ["anna@firma-a.de"], "firma-b sees only its own user")
check([u["name"] for u in query("list", "firma-a")["users"]] == ["Anna", "Ben"], "firma-a sees only its own users")
event, data = command("update", "firma-b", user_id=ben["user_id"], name="Hacked")
check((event, data.get("error_code")) == ("update_failed", "user_not_found"), "firma-b cannot change a user of firma-a", data)
event, data = command("update", "firma-a", user_id=root.get("user_id"), name="Hacked")
check((event, data.get("error_code")) == ("update_failed", "user_not_found"), "a customer cannot change the super_admin", data)
event, data = new("firma-x", "a@x.de", "admin")
check((event, data.get("error_code")) == ("create_failed", "tenant_not_found"), "unknown customer is refused", data)
check(query("list", "firma-x").get("error_code") == "tenant_not_found", "unknown customer cannot be read")
before = rows("system_db", "SELECT count(*) FROM system_users")
event, _ = command("create", "firma-a", lambda m: m.pop("tenantid"), email="no@tenant.de", name="N", role="super_admin", password_hash=HASH)
check(event is None and rows("system_db", "SELECT count(*) FROM system_users") == before,
      "a message without customer creates nobody, above all no super_admin")

print("--- wrong input")
for title, more in {
    "plain text password": {"password_hash": "plain-secret-1"},
    "weak hash": {"password_hash": HASH.replace("m=65536", "m=1024")},
    "other hash type": {"password_hash": "$2b$12$" + "a" * 53},
    "missing hash": {"password_hash": None},
    "wrong e-mail": {"email": "anna"},
    "e-mail with line break": {"email": "a@b.de\nx"},
    "empty name": {"name": "  "},
    "unknown role": {"role": "boss"},
    "role as list": {"role": ["admin"]},
    "unknown field": {"status": "active"},
}.items():
    values = {"email": "new@firma-a.de", "name": "New", "role": "user", "password_hash": HASH, **more}
    event, data = command("create", "firma-a", **values)
    check((event, (data or {}).get("error_code")) == ("create_failed", "invalid_user")
          and "plain-secret" not in json.dumps(data), f"refused: {title}", (event, data))

print("--- login data")
user = query("credentials", "firma-a", email=" ANNA@firma-a.de ")["user"]
check(user and user["password_hash"] == HASH and user["user_id"] == anna["user_id"], "hash is found for the login check", bool(user))
check("password_hash" not in json.dumps(query("list", "firma-a")), "the list has no hashes")
event, data = command("set_password", "firma-a", user_id=ben["user_id"], password_hash=HASH_2, must_change_password=False)
user = query("credentials", "firma-a", email="ben@firma-a.de")["user"]
check(event == "password_set" and user["password_hash"] == HASH_2 and user["must_change_password"] is False,
      "own password stored, no change needed any more", event)
check("argon2" not in json.dumps(data), "result event has no hash")
event, data = command("set_password", "firma-a", user_id=ben["user_id"], password_hash="plain-secret-2", must_change_password=False)
check(data.get("error_code") == "invalid_user" and "plain-secret" not in json.dumps(data), "plain text password is refused", event)

print("--- changing, blocking, deleting")
event, data = command("update", "firma-a", user_id=ben["user_id"], email="Ben.Neu@firma-a.de", name="Ben Neu")
check(event == "updated" and data["user"]["email"] == "ben.neu@firma-a.de", "name and e-mail changed", data)
event, data = command("update", "firma-a", user_id=ben["user_id"], email="anna@firma-a.de")
check(data.get("error_code") == "email_taken", "cannot take the e-mail of a colleague", data)
event, data = command("update", "firma-a", user_id=ben["user_id"], password_hash=HASH)
check(data.get("error_code") == "invalid_user", "update cannot change the password", data)
event, data = command("update", "firma-a", user_id=ben["user_id"], role="super_admin")
check(data.get("error_code") == "invalid_user", "nobody becomes super_admin by an update", data)
for title, name, more in (("blocked", "update", {"status": "blocked"}), ("made a normal user", "update", {"role": "user"}), ("deleted", "delete", {})):
    event, data = command(name, "firma-a", user_id=anna["user_id"], **more)
    check(data.get("error_code") == "last_admin", f"the last admin cannot be {title}", data)
event, data = command("delete", "system", user_id=root["user_id"])
check(data.get("error_code") == "last_admin", "the last super_admin cannot be deleted", data)
check(query("credentials", "firma-a", email="anna@firma-a.de")["user"]["status"] == "active", "the refused changes left nothing behind")
command("update", "firma-a", user_id=ben["user_id"], role="admin")
event, data = command("update", "firma-a", user_id=anna["user_id"], status="blocked")
check(event == "updated" and data["user"]["status"] == "blocked", "with a second admin the first can be blocked", data)
event, data = command("delete", "firma-a", user_id=ben["user_id"])
check(data.get("error_code") == "last_admin", "a blocked admin does not count", data)
command("update", "firma-a", user_id=anna["user_id"], status="active")
event, data = command("delete", "firma-a", user_id=ben["user_id"])
check(event == "deleted", "user deleted", data)
check(query("credentials", "firma-a", email="ben.neu@firma-a.de") == {"user": None}, "a deleted user cannot log in")
event, data = command("set_password", "firma-a", user_id=ben["user_id"], password_hash=HASH, must_change_password=False)
check(data.get("error_code") == "user_not_found", "a deleted user cannot be changed", data)
event, data = new("firma-a", "ben.neu@firma-a.de", "user", "Ben 2")
check(event == "created" and data["user"]["user_id"] != ben["user_id"], "the e-mail of a deleted user is free again", data)
check(rows("firma_a", "SELECT count(*) FROM users") == [(3,)], "the deleted row is kept")

print("--- two admins removing each other at the same moment")
_, data = new("firma-b", "zwei@firma-b.de", "admin", "Zwei")
pair, results = [anna_b["user_id"], data["user"]["user_id"]], []
threads = [threading.Thread(target=lambda u=u: results.append(command("delete", "firma-b", user_id=u)[0])) for u in pair]
[t.start() for t in threads]
[t.join() for t in threads]
check(sorted(map(str, results)) == ["delete_failed", "deleted"], "exactly one of them succeeds", results)

print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
sys.exit(bool(failures))
