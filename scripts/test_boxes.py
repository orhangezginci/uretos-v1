"""
Test of the connector box backend through real RabbitMQ messages: MAC address and key at the first pairing,
pairing again, blocking, and boxes from before the key. Started by test_boxes.sh, never against the running uretOS.
"""
import json
import os
import sys
import time
import uuid

import pika
import psycopg

from cloudevents import build_envelope

os.environ["SYSTEM_DB_URL"] = os.environ["TEST_DB"].replace("+psycopg", "") + "/system_db"
from db import SYSTEM_DB_URL, ensure_schema, normalize_mac  # noqa: E402

URL, EXCHANGE = pika.URLParameters(os.environ["RABBITMQ_URL"]), "uretos.events"
KEY, KEY_2, KEY_3 = "a" * 64, "b" * 64, "c" * 64
MAC, MAC_2 = "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"
failures = 0


def check(ok, title, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {title}" + ("" if ok else f"  -> {detail}"), flush=True)


def send(kind, messagetype, data):
    """-> data of the answer, for commands with the name of the event in front"""
    connection = pika.BlockingConnection(URL)
    channel = connection.channel()
    correlation_id, answers = str(uuid.uuid4()), []
    properties = pika.BasicProperties()
    if messagetype == "command":
        queue = channel.queue_declare("", exclusive=True).method.queue
        channel.queue_bind(queue, EXCHANGE, "uretos.connectorbox.event.#")
    else:
        queue = "amq.rabbitmq.reply-to"
        properties = pika.BasicProperties(reply_to=queue, correlation_id=correlation_id)
    channel.basic_consume(queue, lambda _c, _m, _p, body: answers.append(json.loads(body)), auto_ack=True)
    message = build_envelope(event_type=kind, source="uretos/tests/boxes", data=data, tenant_id="system",
                             messagetype=messagetype, correlation_id=correlation_id)
    channel.basic_publish(EXCHANGE, kind, json.dumps(message).encode(), properties)
    deadline = time.time() + 15
    while not (found := [a for a in answers if a["correlationid"] == correlation_id]) and time.time() < deadline:
        connection.process_data_events(1)
    connection.close()
    if not found:
        raise SystemExit(f"No answer to {kind}")
    return (found[0]["type"].rsplit(".", 1)[1], found[0]["data"]) if messagetype == "command" else found[0]["data"]


def command(name, **data):
    return send(f"uretos.connectorbox.command.{name}", "command", data)


def query(name, **data):
    return send(f"uretos.connectorbox.query.{name}", "query", data)


def by_key(key):
    return query("by_key", key_hash=key)["connector_box"]


def refused(answer, code):
    return answer[0].endswith("_failed") and answer[1].get("error_code") == code


print("--- first start")
event, box = command("create", tenant_id="firma-a", hardware_id="box-1", mac_address="aa-bb-cc-dd-ee-01")
check(event == "created" and box["mac_address"] == MAC and box["status"] == "pending_pairing", "box created, MAC address in one form", box)
check({normalize_mac(m) for m in ("AABB.CCDD.EE01", " aa:bb:cc:dd:ee:01 ")} == {MAC}, "other ways to write it are the same")
check(command("create", tenant_id="firma-a", hardware_id="box-1", mac_address=MAC_2)[0] == "creation_failed", "same hardware ID twice is refused")
check(command("create", tenant_id="firma-a", hardware_id="box-9", mac_address=MAC)[0] == "creation_failed", "same MAC address twice as well")
check(refused(command("create", tenant_id="firma-a", hardware_id="box-9", mac_address="AA:BB"), "invalid_mac"), "and half a MAC address")
check(refused(command("pair", hardware_id="box-9", key_hash=KEY, mac_addresses=[MAC]), "box_not_found"), "an unknown box cannot pair")
for title, macs in (("another", [MAC_2]), ("no", []), ("a broken", ["x", None, 5])):
    check(refused(command("pair", hardware_id="box-1", key_hash=KEY, mac_addresses=macs), "wrong_mac"), f"nor a box with {title} MAC address")
check(command("pair", hardware_id="box-1", key_hash=KEY)[0] == "pairing_failed", "nor one that does not say it")
check(refused(command("pair", hardware_id="box-1", key_hash="secret", mac_addresses=[MAC]), "invalid_key"), "a key that is not hashed is refused")
check(by_key(KEY) is None, "so far no key is known")
event, paired = command("pair", hardware_id="box-1", key_hash=KEY, mac_addresses=["11:22:33:44:55:66", "aa:bb:cc:dd:ee:01"])
check(event == "paired" and paired["status"] == "paired" and paired["box_id"] == box["box_id"], "with one matching MAC address it pairs", paired)
check(by_key(KEY)["hardware_id"] == "box-1" and by_key(KEY)["tenant_id"] == "firma-a", "the key leads to box and customer")
check(command("pair", hardware_id="box-1", key_hash=KEY, mac_addresses=[])[0] == "paired", "the same key again is accepted, if the answer was lost")
check(refused(command("pair", hardware_id="box-1", key_hash=KEY_2, mac_addresses=[MAC]), "already_paired"), "another key is not, even with the right MAC address")
check(command("pair", hardware_id="box-1")[0] == "pairing_failed", "nor pairing without a key")
command("create", tenant_id="firma-b", hardware_id="box-2", mac_address=MAC_2)
check(refused(command("pair", hardware_id="box-2", key_hash=KEY, mac_addresses=[MAC_2]), "invalid_key"), "two boxes cannot share a key")

print("--- blocked and replaced")
event, blocked = command("update", box_id=box["box_id"], blocked=True)
check(event == "updated" and blocked["blocked"] and by_key(KEY)["blocked"], "box blocked", blocked)
check(refused(command("pair", hardware_id="box-1", key_hash=KEY, mac_addresses=[MAC]), "box_blocked"), "it cannot pair")
check(refused(command("update", box_id=box["box_id"], blocked="yes"), "invalid_request"), "only true or false")
command("update", box_id=box["box_id"], blocked=False)
check(not by_key(KEY)["blocked"], "box active again, with the same key")
check(refused(command("reset_pairing", box_id=box["box_id"], mac_address=MAC_2), "mac_taken"), "a MAC address of another box is refused")
check(by_key(KEY) is not None, "and nothing has changed")
event, reset = command("reset_pairing", box_id=box["box_id"], mac_address="AA:BB:CC:DD:EE:03")
check(event == "pairing_reset" and reset["status"] == "pending_pairing" and by_key(KEY) is None, "after the reset the old key is worth nothing", reset)
check(refused(command("pair", hardware_id="box-1", key_hash=KEY, mac_addresses=["AA:BB:CC:DD:EE:03"]), "new_key_needed"), "even with the right MAC address")
check(refused(command("pair", hardware_id="box-1", key_hash=KEY, mac_addresses=[MAC]), "wrong_mac"), "a wrong MAC address learns nothing about the old key")
event, again = command("pair", hardware_id="box-1", key_hash=KEY_2, mac_addresses=["AA:BB:CC:DD:EE:03"])
check(event == "paired" and again["box_id"] == box["box_id"], "the new box pairs and keeps the ID, so machines and history stay", again)
for name, data in (("update", {"blocked": True}), ("reset_pairing", {"mac_address": "AA:BB:CC:DD:EE:04"})):
    check(refused(command(name, box_id="nonsense", **data), "box_not_found"), f"{name} of an unknown box is refused")

print("--- boxes from before the key")
with psycopg.connect(SYSTEM_DB_URL) as conn:  # the table as it was
    conn.execute("DROP TABLE connector_boxes")
    conn.execute("""CREATE TABLE connector_boxes (
        box_id UUID PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id), hardware_id TEXT NOT NULL UNIQUE,
        mac_address TEXT NOT NULL UNIQUE, pairing_token TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending_pairing',
        created_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
    conn.execute("INSERT INTO connector_boxes VALUES (%s, 'firma-a', 'old', 'aa:bb:cc:dd:ee:01', 'token', 'paired')", (box["box_id"],))
ensure_schema()
ensure_schema()
old = query("list")["connector_boxes"]
check(len(old) == 1 and old[0]["status"] == "paired" and old[0]["has_key"] is False, "a paired box stays paired", old)
check(refused(command("pair", hardware_id="old", key_hash=KEY_3, mac_addresses=[MAC_2]), "wrong_mac"), "its first key needs the MAC address too")
event, box = command("pair", hardware_id="old", key_hash=KEY_3, mac_addresses=[MAC])
check(event == "paired" and box["box_id"] == old[0]["box_id"], "then it gets the key without a reset", box)

print("--- secrets")
answers = json.dumps([query("list"), query("by_hardware_id", hardware_id="old"), by_key(KEY_3), box])
check(KEY_3 not in answers and "key_hash" not in answers and "pairing_token" not in answers, "no answer contains the hash of a key", answers)

print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
