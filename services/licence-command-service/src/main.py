"""
licence-command-service

Consumes licence commands from uretos.events, writes to system_db and publishes the result event:

  uretos.licence.command.issue               data: key_hash, max_workplaces
  uretos.licence.command.replace_key         data: key_hash
  uretos.licence.command.update              data: any of max_workplaces, status
  uretos.licence.command.release_workplace   data: workplace_id
  uretos.licence.command.activate            data: key_hash, secret_hash, name [, ip_address, user_agent]

The envelope's tenantid names the customer. Only `activate` is sent with 'system', because the key
itself tells which customer it belongs to. The sender creates the activation key and the secret of a
PC and sends only their SHA-256 hashes, see contracts/activation_key.py.
"""
from __future__ import annotations

import json
import logging
import os

import pika

from cloudevents import build_envelope, loads
from db import activate_workplace, init_db, issue_licence, release_workplace, replace_key, update_licence

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("licence-command-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
QUEUE_NAME = "licence_command_queue"
SOURCE = "uretos/services/licence-command-service"

# command -> (db function, success event, failure event)
COMMANDS = {
    "uretos.licence.command.issue": (
        issue_licence, "uretos.licence.event.issued", "uretos.licence.event.issue_failed"),
    "uretos.licence.command.replace_key": (
        replace_key, "uretos.licence.event.key_replaced", "uretos.licence.event.replace_key_failed"),
    "uretos.licence.command.update": (
        update_licence, "uretos.licence.event.updated", "uretos.licence.event.update_failed"),
    "uretos.licence.command.release_workplace": (
        release_workplace, "uretos.licence.event.workplace_released", "uretos.licence.event.release_workplace_failed"),
    "uretos.licence.command.activate": (
        activate_workplace, "uretos.licence.event.activated", "uretos.licence.event.activate_failed"),
}


def run_command(command: str, tenant_id: str, data: dict) -> tuple[str, dict]:
    """Executes one command. -> (event type, event data)."""
    function, success_type, failure_type = COMMANDS[command]
    licence, reason, code = function(tenant_id, data)
    if reason:
        log.info("%s rejected for '%s': [%s] %s", command, tenant_id, code, reason)
        return failure_type, {"tenant_id": tenant_id, "reason": reason, "error_code": code}
    log.info("%s done for '%s'", command, licence["tenant_id"])
    return success_type, licence


def callback(ch, method, properties, body):
    try:
        envelope = loads(body)
        correlation_id = envelope["correlationid"]
        event_type, event_data = run_command(method.routing_key, envelope["tenantid"], envelope["data"])
        result = build_envelope(
            event_type=event_type,
            source=SOURCE,
            data=event_data,
            tenant_id=event_data["tenant_id"],
            messagetype="event",
            correlation_id=correlation_id,
        )
        ch.basic_publish(
            exchange=EXCHANGE,
            routing_key=event_type,
            body=json.dumps(result).encode("utf-8"),
            properties=pika.BasicProperties(content_type="application/json", correlation_id=correlation_id),
        )
        ch.basic_ack(delivery_tag=method.delivery_tag)

    except Exception as e:
        # Only the type: the message of a validation error repeats the content, including the hash.
        log.error("Error processing a licence command message: %s", type(e).__name__)
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def main():
    log.info("Preparing system database...")
    init_db()

    log.info("Starting licence-command-service consumer...")
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()

    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.queue_declare(queue=QUEUE_NAME, durable=True)
    for command in COMMANDS:
        channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=command)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for licence commands...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
