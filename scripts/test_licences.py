"""
Test of the licence backend through real RabbitMQ messages: activation key, workplaces, limits.
Started by test_licences.sh, never against the running uretOS.
"""
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import uuid

import pika
from sqlalchemy import create_engine, text

import activation_key
from activation_key import ALPHABET, generate_key, hash_key, normalize_key
from cloudevents import build_envelope

URL, EXCHANGE = pika.URLParameters(os.environ["RABBITMQ_URL"]), "uretos.events"
failures = 0


def check(ok, title, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {title}" + ("" if ok else f"  -> {detail}"), flush=True)


def command(action, tenant, /, **data):
    """Sends a command and returns its result event: (short event name, event data)."""
    connection = pika.BlockingConnection(URL)
    channel = connection.channel()
    queue = channel.queue_declare("", exclusive=True).method.queue
    channel.queue_bind(queue, EXCHANGE, "uretos.licence.event.#")
    kind, correlation_id = f"uretos.licence.command.{action}", str(uuid.uuid4())
    message = build_envelope(kind, "uretos/tests/licences", data, tenant, "command", correlation_id)
    channel.basic_publish(EXCHANGE, kind, json.dumps(message).encode())
    result = (None, {})
    for _method, _properties, body in channel.consume(queue, auto_ack=True, inactivity_timeout=5):
        if body is None:
            break
        event = json.loads(body)
        if event["correlationid"] == correlation_id:
            result = (event["type"].removeprefix("uretos.licence.event."), event["data"])
            break
    connection.close()
    return result


def query(name, **data):
    connection = pika.BlockingConnection(URL)
    channel = connection.channel()
    got = []
    # The consumer must exist before the request is sent.
    channel.basic_consume("amq.rabbitmq.reply-to", lambda *a: got.append(json.loads(a[3])), auto_ack=True)
    kind = f"uretos.licence.query.{name}"
    channel.basic_publish(EXCHANGE, kind, json.dumps(build_envelope(kind, "uretos/tests/licences", data, "system", "query")).encode(),
                          pika.BasicProperties(reply_to="amq.rabbitmq.reply-to"))
    end = time.monotonic() + 5
    while not got and time.monotonic() < end:
        connection.process_data_events(time_limit=0.2)
    connection.close()
    return got[0]["data"] if got else {}


def sql(statement):
    engine = create_engine(f"{os.environ['TEST_DB']}/system_db")
    with engine.begin() as conn:
        result = conn.execute(text(statement))
        return [tuple(r) for r in result] if result.returns_rows else None


def secret():
    return hashlib.sha256(secrets.token_bytes(32)).hexdigest()


def activate(key, name="PC", secret_hash=None, **more):
    return command("activate", "system", key_hash=hash_key(normalize_key(key)), secret_hash=secret_hash or secret(), name=name, **more)


print("--- activation key")
keys = {generate_key() for _ in range(2000)}
check(len(keys) == 2000 and all(len(k) == 23 and [len(g) for g in k.split("-")] == [5] * 4 for k in keys), "4 groups of 5, all different")
check(all(normalize_key(k) == k.replace("-", "") for k in keys), "every created key is accepted")
check(not set("".join(keys)) & set("01IO"), "no characters that are easily confused")
key = generate_key()
check(normalize_key(f"  {key.lower().replace('-', ' ')}\n") == key.replace("-", ""), "small letters, spaces and missing dashes are fine")
plain = key.replace("-", "")
typos = [plain[:i] + c + plain[i + 1:] for i in range(20) for c in ALPHABET if c != plain[i]]
check(not any(normalize_key(t) for t in typos), f"every single wrong character is noticed ({len(typos)} tried)")
swaps = missed = 0
for k in keys:
    k = k.replace("-", "")
    for i in range(19):
        if k[i] != k[i + 1]:
            swaps += 1
            missed += normalize_key(k[:i] + k[i + 1] + k[i] + k[i + 2:]) is not None
check(missed / swaps < 0.01, f"swapped neighbours are noticed ({missed} of {swaps} missed)")
check(all(normalize_key(bad) is None for bad in ("", plain[:-1], plain + "A", "ä" * 20)), "wrong length and other characters are refused")
example = next(w.strip(".") for w in activation_key.__doc__.split() if w.count("-") == 3)
check(normalize_key(example) is not None, "the example in the documentation is valid", example)

print("--- issuing a licence")
check(query("list") == {"licences": []} and query("get", tenant_id="firma-a") == {"licence": None}, "nothing there yet")
event, data = command("issue", "firma-a", key_hash=hash_key(normalize_key(key)), max_workplaces=2)
check(event == "issued" and (data["max_workplaces"], data["used_workplaces"]) == (2, 0), "licence for 2 workplaces", data)
check("hash" not in json.dumps(data), "result event has no hash", data)
event, data = command("issue", "firma-a", key_hash=secret(), max_workplaces=2)
check(data.get("error_code") == "licence_exists", "only one licence per customer", data)
event, data = command("issue", "firma-b", key_hash=hash_key(normalize_key(key)), max_workplaces=2)
check(data.get("error_code") == "key_in_use", "two customers cannot have the same key", data)
event, data = command("issue", "firma-x", key_hash=secret(), max_workplaces=2)
check(data.get("error_code") == "tenant_not_found", "unknown customer is refused", data)
for title, more in {"key in plain text": {"key_hash": "plain-secret"}, "no workplaces": {"max_workplaces": 0}, "text as number": {"max_workplaces": "5"},
                    "true as number": {"max_workplaces": True}, "unknown field": {"free": True}}.items():
    event, data = command("issue", "firma-b", **{"key_hash": secret(), "max_workplaces": 2, **more})
    check(data.get("error_code") == "invalid_licence" and "plain-secret" not in json.dumps(data), f"refused: {title}", (event, data))
key_b = generate_key()
command("issue", "firma-b", key_hash=hash_key(normalize_key(key_b)), max_workplaces=5)

print("--- activating PCs")
office = secret()
event, data = activate(key, "Office", office, ip_address="203.0.113.7", user_agent="Firefox, Windows")
first = data.get("workplace_id")
check(event == "activated" and data["tenant_id"] == "firma-a" and data["used_workplaces"] == 1, "the key alone tells the customer", data)
check("hash" not in json.dumps(data) and "203.0.113" not in json.dumps(data), "result event has no hash and no IP address", data)
event, data = activate(key, "Office", office)
check(event == "activated" and data["workplace_id"] == first and data["used_workplaces"] == 1, "the same PC again uses no second place", data)
found = query("workplace", secret_hash=office)["workplace"]
check(found and (found["tenant_id"], found["workplace_id"], found["licence_status"]) == ("firma-a", first, "active"), "the PC is recognized later", found)
check(query("workplace", secret_hash=secret()) == {"workplace": None}, "an unknown PC is not")
event, data = activate(generate_key(), ip_address="203.0.113.9")
check((event, data.get("error_code")) == ("activate_failed", "unknown_key"), "wrong key is refused", data)
event, data = activate(key_b, "Office", office)
check(data.get("error_code") == "invalid_licence", "a PC cannot move to another customer with the same secret", data)
for title, more in {"wrong IP address": {"ip_address": "999.1.1.1"}, "IP address as number": {"ip_address": 1}, "empty name": {"name": " "}}.items():
    values = {"key_hash": hash_key(plain), "secret_hash": secret(), "name": "PC", **more}
    check(command("activate", "system", **values)[1].get("error_code") == "invalid_licence", f"refused: {title}")

print("--- limit")
results = []
threads = [threading.Thread(target=lambda: results.append(activate(key, "Hall"))) for _ in range(4)]
[t.start() for t in threads]
[t.join() for t in threads]
check(sorted(r[1].get("error_code") or r[0] for r in results) == ["activated"] + ["no_free_workplace"] * 3, "4 PCs at once, 1 free place: exactly 1 succeeds", results)
licence = query("get", tenant_id="firma-a")["licence"]
check((licence["used_workplaces"], licence["max_workplaces"]) == (2, 2) and [w["name"] for w in licence["workplaces"]] == ["Office", "Hall"], "2 of 2 in use", licence)
check("hash" not in json.dumps(query("list")), "the list has no hashes")
event, data = command("update", "firma-a", max_workplaces=1)
check(data.get("error_code") == "workplaces_in_use", "the limit cannot go below the PCs in use", data)
event, data = command("update", "firma-a", max_workplaces=3)
check(event == "updated" and activate(key, "Third")[0] == "activated", "one more bought: the same key works again", data)

print("--- replacing a PC")
event, data = command("release_workplace", "firma-b", workplace_id=first)
check(data.get("error_code") == "workplace_not_found", "another customer cannot release it", data)
event, data = command("release_workplace", "firma-a", workplace_id=first)
check(event == "workplace_released" and data["used_workplaces"] == 2, "PC released, its place is free", data)
check(query("workplace", secret_hash=office) == {"workplace": None}, "the old PC is not recognized any more")
check(activate(key, "Office", office)[1].get("error_code") == "invalid_licence", "its old secret cannot be used again")
event, data = activate(key, "Office new")
check(event == "activated" and data["used_workplaces"] == 3, "the new PC takes the place", data)
check(command("release_workplace", "firma-a", workplace_id=first)[1].get("error_code") == "workplace_not_found", "cannot be released twice")

print("--- lost or leaked key")
new_key, hall = generate_key(), secret()
command("update", "firma-a", max_workplaces=10)
activate(key, "Before", hall)
event, data = command("replace_key", "firma-a", key_hash=hash_key(normalize_key(new_key)))
check(event == "key_replaced" and data["used_workplaces"] == 4, "key replaced, the PCs stay", data)
check(activate(key)[1].get("error_code") == "unknown_key", "the old key no longer works")
check(query("workplace", secret_hash=hall)["workplace"] is not None, "PCs activated with the old key keep running")
check(activate(new_key)[0] == "activated", "the new key works")
check(command("replace_key", "firma-a", key_hash=hash_key(normalize_key(key_b)))[1].get("error_code") == "key_in_use", "not the key of another customer")

print("--- blocking")
check(command("update", "firma-a", status="blocked")[0] == "updated", "licence blocked")
check(activate(new_key)[1].get("error_code") == "licence_blocked", "no new PC while it is blocked")
check(query("workplace", secret_hash=hall)["workplace"]["licence_status"] == "blocked", "the login can see the block")
check(query("list")["licences"][1]["status"] == "active", "the other customer is not affected")
check(command("update", "firma-a", status="active")[0] == "updated" and activate(new_key)[0] == "activated", "unblocked, works again")
check(command("update", "firma-a")[1].get("error_code") == "invalid_licence", "empty change is refused")

print("--- activation log")
log = sql("SELECT result, tenant_id, ip_address, user_agent FROM activation_log ORDER BY id")
check(log[0] == ("activated", "firma-a", "203.0.113.7", "Firefox, Windows"), "activation with IP address and browser", log[0])
check(("unknown_key", None, "203.0.113.9", None) in log, "failed attempts are recorded as well")
check(any(r[:2] == ("no_free_workplace", "firma-a") for r in log), "so are attempts without a free place")
sql("UPDATE activation_log SET created_at = now() - interval '91 days' WHERE id = 1")
sql("UPDATE activation_log SET created_at = now() - interval '89 days' WHERE ip_address = '203.0.113.9'")
activate(new_key)
log = sql("SELECT result, ip_address, user_agent FROM activation_log ORDER BY id")
check(log[0] == ("activated", None, None), "after 90 days IP address and browser are gone, the entry stays", log[0])
check(("unknown_key", "203.0.113.9", None) in log, "younger entries keep them")
check(sql("SELECT count(*) FROM licences WHERE key_hash !~ '^[0-9a-f]{64}$'") == [(0,)], "only hashes are stored")

print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
sys.exit(bool(failures))
