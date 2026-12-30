"""
connector-box-command-service

Consumes commands (tenantid="system") and publishes the result as an event with the same correlationid:

  uretos.connectorbox.command.create         -> .event.created        / .event.creation_failed
  uretos.connectorbox.command.pair           -> .event.paired         / .event.pairing_failed
      Sent by the gateway when a box starts for the first time. The box brings its hardware_id, its MAC addresses
      and the key it made for itself; the gateway passes on only the hash of the key.
  uretos.connectorbox.command.reset_pairing  -> .event.pairing_reset  / .event.reset_pairing_failed
      A replaced box may pair again.
  uretos.connectorbox.command.update         -> .event.updated        / .event.update_failed
      Block or unblock a box.

Only a super_admin (through admin-api) or a box (through the gateway) may cause these commands.
"""
from __future__ import annotations

import json
import logging
import os

import pika

from cloudevents import build_envelope, loads
from db import (ConnectorBoxError, ensure_schema, insert_connector_box, pair_connector_box, reset_pairing,
                set_blocked)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("connector-box-command-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
SOURCE = "uretos/services/connector-box-command-service"

# command -> (action, required fields, optional fields, success event, failure event)
COMMANDS = {
    "create": (insert_connector_box, ("tenant_id", "hardware_id", "mac_address"), (), "created", "creation_failed"),
    "pair": (pair_connector_box, ("hardware_id",), ("key_hash", "mac_addresses"), "paired", "pairing_failed"),
    "reset_pairing": (reset_pairing, ("box_id", "mac_address"), (), "pairing_reset", "reset_pairing_failed"),
    "update": (set_blocked, ("box_id", "blocked"), (), "updated", "update_failed"),
}


def execute(name: str, data: dict) -> tuple[str, dict, str]:
    """-> (event, data, tenant)"""
    action, required, optional, success, failure = COMMANDS[name]
    try:
        missing = [f for f in required if data.get(f) in (None, "")]
        if missing:
            raise ConnectorBoxError(f"Missing required fields: {missing}")
        box = action(**{f: data[f] for f in (*required, *optional) if f in data})
    except ConnectorBoxError as exc:
        log.error("%s refused: %s", name, exc)
        return failure, {"reason": str(exc), **({"error_code": exc.code} if exc.code else {})}, "system"
    log.info("%s: box '%s' of tenant '%s'", success, box["hardware_id"], box["tenant_id"])
    return success, box, box["tenant_id"]


def handler(name: str):
    def handle(channel, method, _properties, body: bytes) -> None:
        try:
            envelope = loads(body)
        except Exception:
            log.exception("Rejecting malformed message - not valid CloudEvent envelope")
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
            return
        event, data, tenant_id = execute(name, envelope["data"])
        response = build_envelope(
            event_type=f"uretos.connectorbox.event.{event}", source=SOURCE, data=data, tenant_id=tenant_id,
            messagetype="event", correlation_id=envelope["correlationid"],
        )
        channel.basic_publish(
            exchange=EXCHANGE, routing_key=response["type"], body=json.dumps(response).encode("utf-8"),
            properties=pika.BasicProperties(content_type="application/json"),
        )
        channel.basic_ack(delivery_tag=method.delivery_tag)
    return handle


def main() -> None:
    ensure_schema()

    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.basic_qos(prefetch_count=1)
    for name in COMMANDS:
        queue = f"connector-box-command-service.connectorbox.command.{name}"
        channel.queue_declare(queue=queue, durable=True)
        channel.queue_bind(queue=queue, exchange=EXCHANGE, routing_key=f"uretos.connectorbox.command.{name}")
        channel.basic_consume(queue=queue, on_message_callback=handler(name))

    log.info("connector-box-command-service listening for: %s", ", ".join(COMMANDS))
    try:
        channel.start_consuming()
    except KeyboardInterrupt:
        channel.stop_consuming()

    connection.close()


if __name__ == "__main__":
    main()
