"""
lov-query-service

Answers uretos.lov.query.list with the values of one list in one language.
"""
from __future__ import annotations

import json
import logging
import os

import pika

from cloudevents import build_envelope
from db import list_values

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("lov-query-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
QUEUE_NAME = "lov_query_queue"
SOURCE = "uretos/services/lov-query-service"

LIST_QUERY = "uretos.lov.query.list"
LISTED_EVENT = "uretos.lov.event.listed"
LIST_FAILED_EVENT = "uretos.lov.event.list_failed"


def answer(data: dict) -> tuple[str, dict]:
    """-> (event type, event data) for one list query."""
    lov_type, language_code = data.get("lov_type"), data.get("language_code")
    if not all(isinstance(v, str) and v for v in (lov_type, language_code)):
        return LIST_FAILED_EVENT, {"reason": "'lov_type' and 'language_code' are required.", "error_code": "invalid_query"}
    try:
        items = list_values(lov_type, language_code)
    except Exception:
        log.exception("Reading list '%s' failed", lov_type)
        return LIST_FAILED_EVENT, {"reason": "Internal error.", "error_code": "internal_error"}
    return LISTED_EVENT, {"lov_type": lov_type, "language_code": language_code, "items": items}


def callback(ch, method, properties, body):
    try:
        envelope = json.loads(body)
        correlation_id = envelope.get("correlationid")
        event_type, data = answer(envelope.get("data", {}))

        event = build_envelope(
            event_type=event_type,
            source=SOURCE,
            data=data,
            tenant_id=envelope.get("tenantid", "system"),
            messagetype="event",
            correlation_id=correlation_id,
        )
        ch.basic_publish(
            exchange=EXCHANGE,
            routing_key=event_type,
            body=json.dumps(event).encode("utf-8"),
            properties=pika.BasicProperties(content_type="application/json", correlation_id=correlation_id),
        )
        ch.basic_ack(delivery_tag=method.delivery_tag)

    except Exception:
        log.exception("Error processing lov query message")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def main():
    log.info("Starting lov-query-service consumer...")
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()

    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.queue_declare(queue=QUEUE_NAME, durable=True)
    channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=LIST_QUERY)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for lov queries...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
