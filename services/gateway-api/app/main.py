"""
gateway-api

The entrance for connector boxes. They call this HTTP API instead of ever touching RabbitMQ directly.
Everything for people is somewhere else, behind the login: customers and boxes in admin-api, machines in
shopfloor-bff-api.

Endpoints:
  POST  /v1/connector-boxes/pair
  POST  /v1/connector-boxes/handshake
  POST  /v1/connector-boxes/autoscan
  POST  /v1/connector-boxes/discovered
  POST  /v1/connector-boxes/status
  GET   /v1/connector-boxes/machines
  POST  /v1/telemetry
  PATCH /v1/machines/<machine_id>/status
  GET   /healthz

Every request except /pair and /healthz needs the key of the box: Authorization: Bearer <key>. Which box and which
customer it is comes only from this key, whatever the message says. Never return the hardware_id of another box here.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone

import pika
from flask import Flask, g, jsonify, request

from cloudevents import build_envelope

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("gateway-api")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
SOURCE = "uretos/services/gateway-api"
TIMEOUT_SECONDS = int(os.environ.get("GATEWAY_RPC_TIMEOUT_SECONDS", "60"))

# How long a key is trusted without asking again. A blocked box is shut out after this time at the latest.
KEY_CACHE_SECONDS = float(os.environ.get("BOX_KEY_CACHE_SECONDS", "60"))
# If the box service does not answer, known boxes may go on for this long, so that a restart leaves no gap in the history.
KEY_GRACE_SECONDS = 600
KEY_FORMAT = re.compile(r"[A-Za-z0-9_-]{43,128}")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
_known_keys: dict[str, tuple[float, dict]] = {}  # hash of a key -> (when asked, box)
_known_keys_lock = threading.Lock()


def sent_key_hash() -> str | None:
    """SHA-256 is enough here: the key is 256 random bits, nobody can guess it from the hash."""
    scheme, _, key = request.headers.get("Authorization", "").partition(" ")
    return hashlib.sha256(key.encode()).hexdigest() if scheme == "Bearer" and KEY_FORMAT.fullmatch(key) else None


def box_of_key(key_hash: str) -> dict | None:
    """The box with this key, None if there is none. TimeoutError if nobody can say."""
    now = time.monotonic()
    with _known_keys_lock:
        asked_at, box = _known_keys.get(key_hash, (None, None))
    if box and now - asked_at < KEY_CACHE_SECONDS:
        return box
    try:
        envelope = query_rpc("uretos.connectorbox.query.by_key", {"key_hash": key_hash}, timeout=2 if box else 8)
    except pika.exceptions.AMQPError:
        envelope = None
    if envelope is None:
        if box and now - asked_at < KEY_GRACE_SECONDS:
            return box
        raise TimeoutError
    box = envelope["data"]["connector_box"]
    with _known_keys_lock:
        if box:
            _known_keys[key_hash] = (now, box)
        else:
            _known_keys.pop(key_hash, None)
    return box


@app.before_request
def only_known_boxes():
    if request.path in ("/healthz", "/v1/connector-boxes/pair"):
        return None
    key_hash = sent_key_hash()
    try:
        g.box = box_of_key(key_hash) if key_hash else None
    except TimeoutError:
        return jsonify({"error": "uretOS cannot check the key at the moment.", "error_code": "unavailable"}), 503
    if g.box is None:
        return jsonify({"error": "This box is not known. Pair it first.", "error_code": "unknown_key"}), 401
    if g.box["blocked"]:
        return jsonify({"error": "This box is blocked.", "error_code": "box_blocked"}), 403
    return None


def publish_command_and_wait(command_type: str, data: dict, success_type: str, failure_type: str):
    """
    Fire a command, listen on a temporary exclusive queue bound to the two
    possible outcome routing keys. Not true RabbitMQ RPC (no reply-to) -
    used for commands, which have distinct success/failure event types.
    """
    correlation_id = str(uuid.uuid4())
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)

    result = channel.queue_declare(queue="", exclusive=True)
    listen_queue = result.method.queue
    for routing_key in (success_type, failure_type):
        channel.queue_bind(queue=listen_queue, exchange=EXCHANGE, routing_key=routing_key)

    envelope_out = build_envelope(
        event_type=command_type,
        source=SOURCE,
        data=data,
        tenant_id="system",
        messagetype="command",
        correlation_id=correlation_id,
    )
    channel.basic_publish(
        exchange=EXCHANGE,
        routing_key=command_type,
        body=json.dumps(envelope_out).encode("utf-8"),
        properties=pika.BasicProperties(content_type="application/json"),
    )

    deadline = time.monotonic() + TIMEOUT_SECONDS
    envelope_in = None
    while time.monotonic() < deadline:
        method, properties, body = channel.basic_get(queue=listen_queue, auto_ack=True)
        if body is None:
            time.sleep(0.2)
            continue
        candidate = json.loads(body)
        if candidate.get("correlationid") == correlation_id:
            envelope_in = candidate
            break

    connection.close()
    return envelope_in


def query_rpc(query_type: str, data: dict, timeout: float = TIMEOUT_SECONDS):
    """
    True RabbitMQ RPC via Direct-Reply-To, for query-services that only
    ever answer with a single '<query_type>.result' event type - no
    separate failure routing key exists for reads.
    """
    correlation_id = str(uuid.uuid4())
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)

    envelope_out = build_envelope(
        event_type=query_type,
        source=SOURCE,
        data=data,
        tenant_id="system",
        messagetype="query",
        correlation_id=correlation_id,
    )

    result_holder = {}

    def on_response(ch, method, properties, body):
        if properties.correlation_id == correlation_id:
            result_holder["envelope"] = json.loads(body)
            ch.stop_consuming()

    channel.basic_consume(queue="amq.rabbitmq.reply-to", on_message_callback=on_response, auto_ack=True)
    channel.basic_publish(
        exchange=EXCHANGE,
        routing_key=query_type,
        properties=pika.BasicProperties(
            reply_to="amq.rabbitmq.reply-to",
            correlation_id=correlation_id,
            content_type="application/json",
        ),
        body=json.dumps(envelope_out).encode("utf-8"),
    )

    connection.process_data_events(time_limit=timeout)
    connection.close()

    return result_holder.get("envelope")


def machine_query_error_response(data: dict):
    """Maps the error_code of a machine query result to an HTTP response."""
    status = {
        "tenant_required": 400,
        "box_id_required": 400,
        "tenant_not_found": 404,
    }.get(data.get("error_code"), 500)
    return jsonify({"error": data.get("error", "Machine query failed")}), status


@app.route("/v1/connector-boxes/pair", methods=["POST"])
def pair_connector_box():
    payload = request.get_json(silent=True)
    payload = payload if isinstance(payload, dict) else {}
    hardware_id, mac_addresses, key_hash = payload.get("hardware_id"), payload.get("mac_addresses"), sent_key_hash()

    if not isinstance(hardware_id, str) or not hardware_id or not isinstance(mac_addresses, list) or len(mac_addresses) > 64:
        return jsonify({"error": "hardware_id and mac_addresses are required"}), 400
    if key_hash is None:
        return jsonify({"error": "The box has to send its own key.", "error_code": "unknown_key"}), 401

    log.info("Pairing request for hardware_id=%s", hardware_id)
    envelope = publish_command_and_wait(
        "uretos.connectorbox.command.pair",
        {"hardware_id": hardware_id, "mac_addresses": mac_addresses, "key_hash": key_hash},
        "uretos.connectorbox.event.paired",
        "uretos.connectorbox.event.pairing_failed",
    )

    if envelope is None:
        return jsonify({"error": "Timed out waiting for pairing result"}), 504
    if envelope["type"] == "uretos.connectorbox.event.paired":
        return jsonify({"status": "paired"}), 200
    if envelope["data"].get("error_code") == "new_key_needed":  # only whoever has the old key gets here
        return jsonify({"error": "Pair again with a new key.", "error_code": "new_key_needed"}), 409
    # The same answer for every other reason. Otherwise anybody could try out which IDs and MAC addresses exist.
    # The reason is in the log of connector-box-command-service.
    return jsonify({"error": "Pairing refused.", "error_code": "pairing_refused"}), 403


@app.route("/v1/connector-boxes/machines", methods=["GET"])
def list_machines_of_box():
    envelope = query_rpc(
        "uretos.machine.query.by_box",
        {"box_id": g.box["box_id"], "tenant_id": g.box["tenant_id"]},
    )
    if envelope is None:
        return jsonify({"error": "Timed out waiting for query result"}), 504

    data = envelope.get("data", {})
    if data.get("error_code"):
        return machine_query_error_response(data)
    return jsonify(data.get("machines", [])), 200


@app.route("/v1/connector-boxes/autoscan", methods=["POST"])
def register_autoscan_machines():
    payload = request.get_json(silent=True) or {}
    hardware_id = g.box["hardware_id"]
    machines = payload.get("machines", [])

    log.info("Autoscan registration request for hardware_id=%s, machines_count=%d", hardware_id, len(machines))

    envelope = publish_command_and_wait(
        "uretos.machine.command.register",
        {"hardware_id": hardware_id, "machines": machines},
        "uretos.machine.event.registered",
        "uretos.machine.event.registration_failed",
    )

    if envelope is None:
        return jsonify({"error": "Timed out waiting for machine registration result"}), 504

    if envelope["type"] == "uretos.machine.event.registered":
        return jsonify(envelope["data"]), 200

    reason = envelope["data"].get("reason", "Machine registration failed")
    error_code = envelope["data"].get("error_code")
    # Rule violations are conflicts (409) with a machine readable code; everything else stays 400.
    status = 409 if error_code in ("machine_taken", "box_limit_reached") else 400
    return jsonify({"error": reason, "error_code": error_code}), status

@app.route("/v1/connector-boxes/handshake", methods=["POST"])
def connector_box_handshake():
    box = g.box
    hardware_id = box["hardware_id"]

    # Die Box teilt sich die Maschinen mit den anderen gepairten Boxen des Kunden. Sie erfährt nur deren Anzahl.
    boxes_env = query_rpc("uretos.connectorbox.query.list", {})
    if boxes_env is None:
        return jsonify({"error": "Timed out waiting for query result"}), 504
    paired_boxes = sum(1 for other in boxes_env["data"]["connector_boxes"]
                       if other["tenant_id"] == box["tenant_id"] and other["status"] == "paired")

    # Lizenzkontingent und Status auslesen (Hardware-Hrtlimit max. 5, bei Zahlungsverzug/Sperre 0)
    raw_max_machines = box.get("max_machines", 5)
    license_status = box.get("license_status", "active")

    if license_status in ("suspended", "overdue", "revoked"):
        max_machines = 0
    else:
        max_machines = min(int(raw_max_machines), 5)

    log.info("Handshake successful for box: %s (max_machines=%d, status=%s)", hardware_id, max_machines, license_status)
    return jsonify({
        "status": "ok",
        "box_id": box.get("box_id"),
        "tenant_id": box.get("tenant_id"),
        "paired_boxes": paired_boxes,
        "licensing": {
            "max_machines": max_machines,
            "status": license_status
        },
        "message": "Handshake accepted. Proceed with autoscan."
    }), 200


@app.route("/v1/machines/<machine_id>/status", methods=["PATCH"])
def update_machine_status(machine_id: str):
    payload = request.get_json(silent=True) or {}
    status = payload.get("status")  # "ok", "warning", "error"
    error_code = payload.get("error_code")
    tenant_id = g.box["tenant_id"]

    if not status:
        return jsonify({"error": "status is required"}), 400

    if status not in ("ok", "warning", "error"):
        return jsonify({"error": "Invalid status value. Must be 'ok', 'warning', or 'error'"}), 400

    log.info("Status update request for machine_id=%s, status=%s", machine_id, status)

    # CloudEvent für den Statuswechsel erzeugen und über RabbitMQ publizieren
    envelope_out = build_envelope(
        event_type="uretos.machine.event.status_changed",
        source=SOURCE,
        data={
            "machine_id": machine_id,
            "tenant_id": tenant_id,
            "status": status,
            "error_code": error_code,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
        tenant_id=tenant_id,
        messagetype="event",
    )

    try:
        connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
        channel = connection.channel()
        channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key="uretos.machine.event.status_changed",
            body=json.dumps(envelope_out).encode("utf-8"),
            properties=pika.BasicProperties(content_type="application/json"),
        )
        connection.close()
    except Exception as exc:
        log.error("Failed to publish machine status event: %s", exc)
        return jsonify({"error": "Internal broker error"}), 500

    return jsonify({"success": True, "machine_id": machine_id, "status": status}), 200
    
DISCOVERED_STATES = ("assigned", "limit", "rejected")
DISCOVERED_MAX_MACHINES = 500
DISCOVERED_FIELDS = ("uid", "name", "manufacturer", "model", "serial_number", "endpoint_url", "product_instance_uri")


def publish_event(event_type: str, data: dict, tenant_id: str) -> None:
    """Fire-and-forget: publishes a CloudEvent, no reply expected."""
    envelope_out = build_envelope(
        event_type=event_type, source=SOURCE, data=data, tenant_id=tenant_id, messagetype="event",
    )
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    try:
        channel = connection.channel()
        channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=event_type,
            body=json.dumps(envelope_out).encode("utf-8"),
            properties=pika.BasicProperties(content_type="application/json"),
        )
    finally:
        connection.close()


@app.route("/v1/connector-boxes/discovered", methods=["POST"])
def report_discovered_machines():
    """
    A box reports EVERYTHING it currently sees on its network - including machines
    it could not take over (box limit reached, claimed by another box). This is a
    snapshot (observation), not a registration: it never changes assignments.

    Published as event `uretos.connectorbox.event.machines_discovered`; consumers
    upsert by (tenant_id, uid) and may treat machines missing from a later snapshot
    of the same box as "not seen anymore". Fire-and-forget on purpose: while no
    consumer exists the event is simply dropped by the topic exchange, the box
    never waits for it.
    """
    payload = request.get_json(silent=True) or {}
    box = g.box
    hardware_id = box["hardware_id"]
    machines = payload.get("machines")

    if not isinstance(machines, list) or len(machines) > DISCOVERED_MAX_MACHINES:
        return jsonify({"error": f"machines must be a list with at most {DISCOVERED_MAX_MACHINES} entries"}), 400

    # Whitelist fields: whatever else a client sends never reaches the event bus.
    clean = []
    for i, m in enumerate(machines):
        if not isinstance(m, dict) or not m.get("uid"):
            return jsonify({"error": f"machines[{i}].uid is required"}), 400
        if m.get("state") not in DISCOVERED_STATES:
            return jsonify({"error": f"machines[{i}].state must be one of {list(DISCOVERED_STATES)}"}), 400
        entry = {k: m.get(k) for k in DISCOVERED_FIELDS}
        entry["state"] = m["state"]
        entry["reason"] = str(m.get("reason") or "")[:300]
        clean.append(entry)

    try:
        publish_event(
            "uretos.connectorbox.event.machines_discovered",
            {
                "hardware_id": hardware_id,
                "box_id": box.get("box_id"),
                "tenant_id": box.get("tenant_id"),
                "machines": clean,
                "reported_at": datetime.now(timezone.utc).isoformat(),
            },
            tenant_id=box.get("tenant_id"),
        )
    except Exception as exc:
        log.error("Failed to publish machines_discovered event: %s", exc)
        return jsonify({"error": "Internal broker error"}), 500

    log.info("Discovered report: hardware_id=%s, machines=%d", hardware_id, len(clean))
    return jsonify({"success": True, "count": len(clean)}), 202


@app.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok"}), 200


@app.route("/v1/connector-boxes/status", methods=["POST"])
def update_connector_box_status():
    payload = request.get_json(silent=True) or {}
    hardware_id = g.box["hardware_id"]
    status = payload.get("status")

    if not status:
        return jsonify({"error": "status is required"}), 400

    try:
        publish_event("uretos.connectorbox.event.status_reported", {"hardware_id": hardware_id, "status": status}, "system")
    except Exception as exc:
        log.error("Failed to publish box status event: %s", exc)
        return jsonify({"error": "Internal broker error"}), 500
    return jsonify({"success": True, "hardware_id": hardware_id, "status": status}), 200


@app.route("/v1/telemetry", methods=["POST"])
def receive_generic_telemetry():
    payload = request.get_json(silent=True) or {}
    hardware_id, tenant_id = g.box["hardware_id"], g.box["tenant_id"]
    machine_id = payload.get("machine_id")
    telemetry_data = payload.get("telemetry", {})

    if not machine_id:
        return jsonify({"error": "machine_id is required"}), 400

    if not isinstance(telemetry_data, dict):
        return jsonify({"error": "telemetry must be a dictionary"}), 400

    try:
        publish_event(
            "uretos.machine.event.telemetry_updated",
            {
                "machine_id": machine_id,
                "hardware_id": hardware_id,
                "telemetry": telemetry_data,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
            tenant_id=tenant_id,
        )
    except Exception as exc:
        log.error("Failed to publish telemetry event: %s", exc)
        return jsonify({"error": "Internal broker error"}), 500

    log.debug("Published telemetry for machine_id=%s under tenant_id=%s", machine_id, tenant_id)
    return jsonify({"status": "published", "tenant_id": tenant_id}), 200

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
