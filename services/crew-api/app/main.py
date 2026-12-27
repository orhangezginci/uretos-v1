"""
crew-api

REST interface of the crew management module. No database access and no business rules:
it sends commands and queries over RabbitMQ and returns the reply as the HTTP response.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid

import pika
from flask import Flask, jsonify, request

from cloudevents import build_envelope

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("crew-api")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
SOURCE = "uretos/services/crew-api"
TIMEOUT_SECONDS = int(os.environ.get("CREW_API_RPC_TIMEOUT_SECONDS", "15"))

# error_code of a failed command -> HTTP status (everything else: 500)
ERROR_STATUS = {
    "invalid_crew_member": 400,
    "tenant_not_found": 404,
    "member_not_found": 404,
    "invalid_assignment": 400,
    "invalid_requirement": 400,
    "machine_not_found": 404,
    "assignment_not_found": 404,
    "role_taken": 409,
    "clearance_too_low": 409,
    "training_not_allowed": 409,
    "requirement_conflict": 409,
    "tenant_db_unreachable": 503,
}

app = Flask(__name__)


@app.after_request
def _add_cors_headers(response):
    """Allow the crew cockpit POC (and other same-origin UI clients) to call this API."""
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Accept"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    return response


def publish_command_and_wait(command_type: str, data: dict, tenant_id: str, success_type: str, failure_type: str):
    """Sends a command and returns the matching success or failure event, or None on timeout."""
    correlation_id = str(uuid.uuid4())
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    try:
        channel = connection.channel()
        channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)

        listen_queue = channel.queue_declare(queue="", exclusive=True).method.queue
        for routing_key in (success_type, failure_type):
            channel.queue_bind(queue=listen_queue, exchange=EXCHANGE, routing_key=routing_key)

        envelope = build_envelope(
            event_type=command_type,
            source=SOURCE,
            data=data,
            tenant_id=tenant_id,
            messagetype="command",
            correlation_id=correlation_id,
        )
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=command_type,
            body=json.dumps(envelope).encode("utf-8"),
            properties=pika.BasicProperties(content_type="application/json"),
        )

        deadline = time.monotonic() + TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            _, _, body = channel.basic_get(queue=listen_queue, auto_ack=True)
            if body is None:
                time.sleep(0.1)
                continue
            reply = json.loads(body)
            if reply.get("correlationid") == correlation_id:
                return reply
        return None
    finally:
        connection.close()


def query_rpc(query_type: str, data: dict, tenant_id: str):
    """RabbitMQ RPC via Direct-Reply-To, like gateway-api. Returns the reply, or None on timeout."""
    correlation_id = str(uuid.uuid4())
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    try:
        channel = connection.channel()
        channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
        replies = []

        def on_response(_ch, _method, properties, body):
            if properties.correlation_id == correlation_id:
                replies.append(json.loads(body))

        channel.basic_consume(queue="amq.rabbitmq.reply-to", on_message_callback=on_response, auto_ack=True)
        envelope = build_envelope(
            event_type=query_type,
            source=SOURCE,
            data=data,
            tenant_id=tenant_id,
            messagetype="query",
            correlation_id=correlation_id,
        )
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=query_type,
            body=json.dumps(envelope).encode("utf-8"),
            properties=pika.BasicProperties(
                content_type="application/json",
                reply_to="amq.rabbitmq.reply-to",
                correlation_id=correlation_id,
            ),
        )

        deadline = time.monotonic() + TIMEOUT_SECONDS
        while not replies and (remaining := deadline - time.monotonic()) > 0:
            connection.process_data_events(time_limit=remaining)
        return replies[0] if replies else None
    finally:
        connection.close()


@app.route("/api/v1/crew/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok", "service": "crew-api"})


@app.route("/api/v1/crew", methods=["GET"])
def list_crew():
    tenant_id = request.args.get("tenant_id")
    if not tenant_id:
        return jsonify({"error": "'tenant_id' is required."}), 400

    try:
        reply = query_rpc("uretos.crew.query.list", {"tenant_id": tenant_id}, tenant_id)
    except pika.exceptions.AMQPError:
        log.exception("RabbitMQ not reachable")
        return jsonify({"error": "Message broker not reachable."}), 503

    if reply is None:
        return jsonify({"error": "No reply from crew-query-service."}), 504

    data = reply["data"]
    if data.get("error_code"):
        status = ERROR_STATUS.get(data["error_code"], 500)
        return jsonify({"error": data.get("error"), "error_code": data["error_code"]}), status

    return jsonify({"members": data["members"], "requirements": data["requirements"]}), 200


@app.route("/api/v1/crew", methods=["POST"])
def create_member():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "A JSON object is required."}), 400

    tenant_id = body.pop("tenant_id", None)
    if not isinstance(tenant_id, str) or not tenant_id:
        return jsonify({"error": "'tenant_id' is required."}), 400

    try:
        reply = publish_command_and_wait(
            "uretos.crew.command.create",
            body,
            tenant_id,
            "uretos.crew.event.created",
            "uretos.crew.event.create_failed",
        )
    except pika.exceptions.AMQPError:
        log.exception("RabbitMQ not reachable")
        return jsonify({"error": "Message broker not reachable."}), 503

    if reply is None:
        return jsonify({"error": "No reply from crew-command-service."}), 504

    data = reply["data"]
    if reply["type"] == "uretos.crew.event.create_failed":
        status = ERROR_STATUS.get(data.get("error_code"), 500)
        return jsonify({"error": data.get("reason"), "error_code": data.get("error_code")}), status

    return jsonify({"member": data["member"]}), 201


@app.route("/api/v1/crew/<member_id>", methods=["PATCH"])
def update_member(member_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "A JSON object is required."}), 400

    tenant_id = body.pop("tenant_id", None)
    if not isinstance(tenant_id, str) or not tenant_id:
        return jsonify({"error": "'tenant_id' is required."}), 400

    try:
        reply = publish_command_and_wait(
            "uretos.crew.command.update",
            {**body, "member_id": member_id},  # the id in the URL wins
            tenant_id,
            "uretos.crew.event.updated",
            "uretos.crew.event.update_failed",
        )
    except pika.exceptions.AMQPError:
        log.exception("RabbitMQ not reachable")
        return jsonify({"error": "Message broker not reachable."}), 503

    if reply is None:
        return jsonify({"error": "No reply from crew-command-service."}), 504

    data = reply["data"]
    if reply["type"] == "uretos.crew.event.update_failed":
        status = ERROR_STATUS.get(data.get("error_code"), 500)
        return jsonify({"error": data.get("reason"), "error_code": data.get("error_code")}), status

    return jsonify({"member": data["member"]}), 200


@app.route("/api/v1/crew/<member_id>", methods=["DELETE"])
def delete_member(member_id):
    tenant_id = request.args.get("tenant_id")
    if not tenant_id:
        return jsonify({"error": "'tenant_id' is required."}), 400

    try:
        reply = publish_command_and_wait(
            "uretos.crew.command.delete",
            {"member_id": member_id},
            tenant_id,
            "uretos.crew.event.deleted",
            "uretos.crew.event.delete_failed",
        )
    except pika.exceptions.AMQPError:
        log.exception("RabbitMQ not reachable")
        return jsonify({"error": "Message broker not reachable."}), 503

    if reply is None:
        return jsonify({"error": "No reply from crew-command-service."}), 504

    data = reply["data"]
    if reply["type"] == "uretos.crew.event.delete_failed":
        status = ERROR_STATUS.get(data.get("error_code"), 500)
        return jsonify({"error": data.get("reason"), "error_code": data.get("error_code")}), status

    return "", 204


def run_crew_command(command: str, data: dict, tenant_id: str, success: str, failure: str):
    """Sends one command. -> (event data, None) on success, (None, error response) otherwise."""
    try:
        reply = publish_command_and_wait(
            f"uretos.crew.command.{command}", data, tenant_id,
            f"uretos.crew.event.{success}", f"uretos.crew.event.{failure}",
        )
    except pika.exceptions.AMQPError:
        log.exception("RabbitMQ not reachable")
        return None, (jsonify({"error": "Message broker not reachable."}), 503)

    if reply is None:
        return None, (jsonify({"error": "No reply from crew-command-service."}), 504)

    result = reply["data"]
    if reply["type"] == f"uretos.crew.event.{failure}":
        status = ERROR_STATUS.get(result.get("error_code"), 500)
        return None, (jsonify({"error": result.get("reason"), "error_code": result.get("error_code")}), status)
    return result, None


@app.route("/api/v1/crew/<member_id>/machines/<machine_id>", methods=["PUT"])
def assign_machine(member_id, machine_id):
    tenant_id = (request.get_json(silent=True) or {}).get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id:
        return jsonify({"error": "'tenant_id' is required."}), 400

    _, error = run_crew_command(
        "assign", {"member_id": member_id, "machine_id": machine_id}, tenant_id, "assigned", "assign_failed")
    return error or (jsonify({"assignment": {"member_id": member_id, "machine_id": machine_id}}), 200)


@app.route("/api/v1/crew/<member_id>/machines/<machine_id>", methods=["DELETE"])
def unassign_machine(member_id, machine_id):
    tenant_id = request.args.get("tenant_id")
    if not tenant_id:
        return jsonify({"error": "'tenant_id' is required."}), 400

    _, error = run_crew_command(
        "unassign", {"member_id": member_id, "machine_id": machine_id}, tenant_id, "unassigned", "unassign_failed")
    return error or ("", 204)


@app.route("/api/v1/crew/machines/<machine_id>/requirement", methods=["PUT"])
def set_requirement(machine_id):
    body = request.get_json(silent=True) or {}
    tenant_id = body.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id:
        return jsonify({"error": "'tenant_id' is required."}), 400

    level = body.get("min_clearance_level")
    _, error = run_crew_command(
        "set_requirement", {"machine_id": machine_id, "min_clearance_level": level}, tenant_id,
        "requirement_set", "set_requirement_failed")
    return error or (jsonify({"requirement": {"machine_id": machine_id, "min_clearance_level": level}}), 200)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
