"""
lov-query-service

Answers list queries via Direct-Reply-To, like machine-query-service:

  uretos.lov.query.list   data: {"lov_type": ..., "language_code": ...}

The single '<query_type>.result' reply holds the values of one list in one language.
Errors are reported inside that reply ("error_code" + "error"), so that the BFF does not
run into its RPC timeout.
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

QUERY_LIST = "uretos.lov.query.list"


def run_query(event_type: str, data: dict) -> dict:
    """-> {"lov_type", "language_code", "items"}, on failure no items but "error_code" and "error"."""
    if event_type != QUERY_LIST:
        return {"items": [], "error_code": "unsupported_query", "error": f"Unsupported query '{event_type}'"}

    lov_type, language_code = data.get("lov_type"), data.get("language_code")
    if not all(isinstance(v, str) and v for v in (lov_type, language_code)):
        return {"items": [], "error_code": "invalid_query", "error": "'lov_type' and 'language_code' are required."}

    try:
        return {"lov_type": lov_type, "language_code": language_code, "items": list_values(lov_type, language_code)}
    except Exception:
        log.exception("Reading list '%s' failed", lov_type)
        return {"items": [], "error_code": "internal_error", "error": "Internal error."}


def callback(ch, method, properties, body):
    try:
        if not properties.reply_to:
            log.error("Query received without AMQP reply_to - cannot answer, dropping")
            ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
            return

        envelope = json.loads(body)
        event_type = envelope.get("type")
        correlation_id = envelope.get("correlationid")

        reply = build_envelope(
            event_type=f"{event_type}.result",
            source=SOURCE,
            data=run_query(event_type, envelope.get("data", {})),
            tenant_id=envelope.get("tenantid", "system"),
            messagetype="query",
            correlation_id=correlation_id,
        )
        ch.basic_publish(
            exchange="",
            routing_key=properties.reply_to,
            body=json.dumps(reply).encode("utf-8"),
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
    channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=QUERY_LIST)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for lov queries...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
