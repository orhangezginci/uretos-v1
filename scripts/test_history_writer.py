"""Tests that the history writer handles every event once, by its type and with its own time. Writes nothing.

  docker exec -i timescale-writer-service python - < scripts/test_history_writer.py
"""
import json
import logging
import os
import sys
from datetime import datetime
from types import SimpleNamespace

sys.path.insert(0, os.environ.get("SERVICE_DIR", os.getcwd()))
import main as writer  # noqa: E402
from cloudevents import build_envelope  # noqa: E402

logging.disable(logging.CRITICAL)
STATUS, TELEMETRY, T = "uretos.machine.event.status_changed", "uretos.machine.event.telemetry_updated", "test-tenant"
failed, calls = 0, []


def fake_state(tenant_id, machine_id, status, error_code, at):
    if tenant_id == "gone":
        raise writer.TenantNotFound(tenant_id)
    if status == "crash":
        raise RuntimeError("database down")
    calls.append(("state", machine_id, status, error_code, at))


writer.insert_machine_state = fake_state
writer.insert_telemetry = lambda **row: calls.append(("telemetry", row["machine_id"], row["temperature"], row["at"]))


class Channel:
    def __init__(self):
        self.answers, self.binds, self.consumers = [], [], []

    def basic_ack(self, delivery_tag):
        self.answers.append("ack")

    def basic_nack(self, delivery_tag, requeue):
        self.answers.append("requeue" if requeue else "drop")

    def queue_bind(self, queue, exchange, routing_key):
        self.binds.append(routing_key)

    def basic_consume(self, queue, on_message_callback):
        self.consumers.append(on_message_callback)

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def send(event_type, data, tenant=T, time="2026-01-02T03:04:05+00:00", raw=None):
    calls.clear()
    channel = Channel()
    body = raw if raw is not None else json.dumps({**build_envelope(event_type=event_type, source="test", data=data, tenant_id=tenant), "time": time})
    writer.callback(channel, SimpleNamespace(delivery_tag=1), None, body)
    return list(calls), channel.answers


def check(label, actual, expected):
    global failed
    failed += actual != expected
    print(f"[{'PASS' if actual == expected else 'FAIL'}] {label}" + ("" if actual == expected else f": {actual!r} != {expected!r}"))


at = datetime.fromisoformat("2026-01-02T03:04:05+00:00")
check("status event: one state with the event's time", send(STATUS, {"machine_id": "A", "status": "error", "error_code": "E1"}),
      ([("state", "A", "error", "E1", at)], ["ack"]))
check("telemetry with status: one row and the state", send(TELEMETRY, {"machine_id": "A", "telemetry": {"temperature": 40, "status": "ok"}}),
      ([("telemetry", "A", 40, at), ("state", "A", "ok", None, at)], ["ack"]))
check("telemetry without status: only the row", send(TELEMETRY, {"machine_id": "A", "telemetry": {"temperature": 41}}),
      ([("telemetry", "A", 41, at)], ["ack"]))
check("time ending in Z is understood", send(STATUS, {"machine_id": "A", "status": "ok"}, time="2026-01-02T03:04:05Z")[0][0][-1], at)
check("status event without status: dropped", send(STATUS, {"machine_id": "A"}), ([], ["drop"]))
check("no machine: dropped", send(TELEMETRY, {"telemetry": {"temperature": 1}}), ([], ["drop"]))
check("unknown event type: dropped", send("uretos.machine.event.other", {"machine_id": "A"}), ([], ["drop"]))
check("unknown tenant: dropped", send(STATUS, {"machine_id": "A", "status": "ok"}, tenant="gone"), ([], ["drop"]))
check("not a valid message: dropped, writer keeps running", send(None, None, raw=b"no json"), ([], ["drop"]))
check("error while saving: dropped, writer keeps running", send(STATUS, {"machine_id": "A", "status": "crash"}), ([], ["drop"]))

channel = Channel()
writer.pika = SimpleNamespace(URLParameters=lambda url: url, BlockingConnection=lambda _: SimpleNamespace(channel=lambda: channel, close=lambda: None))
writer.main()
check("exactly one consumer on the queue", channel.consumers, [writer.callback])
check("it receives both event types", sorted(channel.binds), [STATUS, TELEMETRY])
sys.exit(1 if failed else 0)
