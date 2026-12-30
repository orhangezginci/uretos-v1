"""
Commands and queries over RabbitMQ.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid

import pika

from cloudevents import build_envelope

log = logging.getLogger("admin-api.bus")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
SOURCE = "uretos/services/admin-api"
TIMEOUT_SECONDS = int(os.environ.get("ADMIN_API_RPC_TIMEOUT_SECONDS", "15"))


class Unavailable(Exception):
    """RabbitMQ or the service behind it does not answer."""


class Rejected(Exception):
    """The service refused the command. `reason` is safe for clients."""

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def _send(kind: str, messagetype: str, tenant_id: str, data: dict, prepare, timeout: float = TIMEOUT_SECONDS):
    """prepare(channel, replies, correlation_id) starts listening and returns the message properties."""
    correlation_id, replies = str(uuid.uuid4()), []
    try:
        connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
        try:
            channel = connection.channel()
            channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
            properties = prepare(channel, replies, correlation_id)
            envelope = build_envelope(kind, SOURCE, data, tenant_id, messagetype, correlation_id)
            channel.basic_publish(EXCHANGE, kind, json.dumps(envelope).encode("utf-8"), properties)
            deadline = time.monotonic() + timeout
            while not replies and (remaining := deadline - time.monotonic()) > 0:
                connection.process_data_events(time_limit=remaining)
        finally:
            if connection.is_open:
                connection.close()
    except pika.exceptions.AMQPError as e:
        log.error("RabbitMQ not reachable: %s", type(e).__name__)
        raise Unavailable from None
    if not replies:
        log.error("No answer to %s", kind)
        raise Unavailable
    return replies[0]


def command(kind: str, tenant_id: str, data: dict, success_type: str, failure_type: str, *,
            failure_code: str = "internal_error", timeout: float = TIMEOUT_SECONDS) -> dict:
    """Sends a command and returns the data of its success event. failure_code: for services that send only a reason."""
    def prepare(channel, replies, correlation_id):
        def on_event(_ch, _method, _properties, body):
            event = json.loads(body)
            if event.get("correlationid") == correlation_id:
                replies.append(event)

        queue = channel.queue_declare(queue="", exclusive=True).method.queue
        for routing_key in (success_type, failure_type):
            channel.queue_bind(queue=queue, exchange=EXCHANGE, routing_key=routing_key)
        channel.basic_consume(queue=queue, on_message_callback=on_event, auto_ack=True)
        return pika.BasicProperties(content_type="application/json")

    event = _send(kind, "command", tenant_id, data, prepare, timeout)
    if event["type"] == success_type:
        return event["data"]
    code = event["data"].get("error_code", failure_code)
    if code in ("internal_error", "tenant_db_unreachable", "system_db_unreachable"):
        raise Unavailable
    raise Rejected(code, event["data"].get("reason", "Refused."))


def query(kind: str, tenant_id: str, data: dict) -> dict:
    """RabbitMQ RPC via Direct-Reply-To. Returns the data of the reply."""
    def prepare(channel, replies, correlation_id):
        def on_reply(_ch, _method, properties, body):
            if properties.correlation_id == correlation_id:
                replies.append(json.loads(body))

        channel.basic_consume(queue="amq.rabbitmq.reply-to", on_message_callback=on_reply, auto_ack=True)
        return pika.BasicProperties(
            content_type="application/json", reply_to="amq.rabbitmq.reply-to", correlation_id=correlation_id)

    data = _send(kind, "query", tenant_id, data, prepare)["data"]
    if data.get("error_code") == "tenant_not_found":
        raise Rejected(data["error_code"], data.get("error", "Tenant not found."))
    if data.get("error_code"):
        log.error("%s failed: %s", kind, data["error_code"])
        raise Unavailable
    return data
