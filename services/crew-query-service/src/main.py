"""
crew-query-service

Answers crew queries via Direct-Reply-To, like machine-query-service:

  uretos.crew.query.list   data: {"tenant_id": ...}

The single '<query_type>.result' reply holds the crew members of the tenant, their machines
and the clearance levels the machines require. Errors are reported inside that reply
("error_code" + "error"), so that crew-api does not run into its RPC timeout.
"""
from __future__ import annotations

import json
import logging
import os

import pika

from cloudevents import build_envelope
from db import TenantNotFound, read_crew

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("crew-query-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
QUEUE_NAME = "crew_query_queue"
SOURCE = "uretos/services/crew-query-service"

QUERY_LIST = "uretos.crew.query.list"


def run_query(event_type: str, data: dict) -> dict:
    """-> {"members": [...], "requirements": [...]}, on failure empty lists with "error_code" and "error"."""
    def failed(code: str, error: str) -> dict:
        return {"members": [], "requirements": [], "error_code": code, "error": error}

    if event_type != QUERY_LIST:
        return failed("unsupported_query", f"Unsupported query '{event_type}'")
    tenant_id = data.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id:
        return failed("tenant_required", "tenant_id is required")

    try:
        return read_crew(tenant_id)
    except TenantNotFound as e:
        return failed("tenant_not_found", str(e))
    except Exception:
        log.exception("Reading the crew of tenant '%s' failed", tenant_id)
        return failed("internal_error", "Internal error.")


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
        log.exception("Error processing crew query message")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def main():
    log.info("Starting crew-query-service consumer...")
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()

    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.queue_declare(queue=QUEUE_NAME, durable=True)
    channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=QUERY_LIST)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for crew queries...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
