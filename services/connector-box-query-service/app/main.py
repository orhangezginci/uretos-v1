"""
connector-box-query-service

Consumes:
  - uretos.connectorbox.query.list
  - uretos.connectorbox.query.by_hardware_id
  - uretos.connectorbox.query.by_key          (hash of the key a box sends with every request)
Replies directly via RabbitMQ's Direct-Reply-To mechanism.

Read-only - never writes to system-postgres.
"""
from __future__ import annotations

import json
import logging
import os

import pika

from cloudevents import build_envelope, loads
from db import get_connector_box_by_hardware_id, get_connector_box_by_key, list_connector_boxes

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("connector-box-query-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
SOURCE = "uretos/services/connector-box-query-service"

# query -> (queue, answer)
QUERIES = {
    "list": ("list", lambda data: {"connector_boxes": list_connector_boxes()}),
    "by_hardware_id": ("hardware_id", lambda data: {
        "connector_box": get_connector_box_by_hardware_id(data["hardware_id"]) if data.get("hardware_id") else None}),
    "by_key": ("by_key", lambda data: {
        "connector_box": get_connector_box_by_key(data["key_hash"]) if data.get("key_hash") else None}),
}


def handler(name: str, answer):
    def handle(channel, method, properties, body: bytes) -> None:
        try:
            envelope = loads(body)
        except Exception:
            log.exception("Rejecting malformed message - not valid CloudEvent envelope")
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
            return
        if not properties.reply_to:
            log.error("Query received without AMQP reply_to - cannot answer, dropping")
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
            return

        response = build_envelope(
            event_type=f"uretos.connectorbox.query.{name}.result", source=SOURCE, data=answer(envelope.get("data", {})),
            tenant_id="system", messagetype="event", correlation_id=envelope["correlationid"],
        )
        channel.basic_publish(
            exchange="", routing_key=properties.reply_to, body=json.dumps(response).encode("utf-8"),
            properties=pika.BasicProperties(correlation_id=properties.correlation_id, content_type="application/json"),
        )
        channel.basic_ack(delivery_tag=method.delivery_tag)
        log.info("Answered connector-box query '%s'", name)
    return handle


def main() -> None:
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.basic_qos(prefetch_count=1)
    for name, (queue_name, answer) in QUERIES.items():
        queue = f"connector-box-query-service.connectorbox.query.{queue_name}"
        channel.queue_declare(queue=queue, durable=True)
        channel.queue_bind(queue=queue, exchange=EXCHANGE, routing_key=f"uretos.connectorbox.query.{name}")
        channel.basic_consume(queue=queue, on_message_callback=handler(name, answer))

    log.info("connector-box-query-service listening for: %s", ", ".join(QUERIES))
    try:
        channel.start_consuming()
    except KeyboardInterrupt:
        channel.stop_consuming()

    connection.close()


if __name__ == "__main__":
    main()
