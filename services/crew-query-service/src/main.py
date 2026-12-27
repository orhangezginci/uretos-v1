"""
crew-query-service

Answers uretos.crew.query.list with the crew members of one tenant, their machines
and the clearance levels the machines require.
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

LIST_QUERY = "uretos.crew.query.list"
LISTED_REPLY = "uretos.crew.query.listed"
LIST_FAILED_REPLY = "uretos.crew.query.list_failed"


def answer(tenant_id: str) -> tuple[str, dict]:
    """-> (reply type, reply data) for one list query."""
    try:
        crew = read_crew(tenant_id)
    except TenantNotFound as e:
        return LIST_FAILED_REPLY, {"tenant_id": tenant_id, "reason": str(e), "error_code": "tenant_not_found"}
    except Exception:
        log.exception("Reading the crew of tenant '%s' failed", tenant_id)
        return LIST_FAILED_REPLY, {"tenant_id": tenant_id, "reason": "Internal error.", "error_code": "internal_error"}
    return LISTED_REPLY, {"tenant_id": tenant_id, **crew}


def callback(ch, method, properties, body):
    try:
        envelope = json.loads(body)
        correlation_id = envelope.get("correlationid")
        tenant_id = envelope.get("tenantid", "system")
        reply_type, data = answer(tenant_id)

        reply = build_envelope(
            event_type=reply_type,
            source=SOURCE,
            data=data,
            tenant_id=tenant_id,
            messagetype="event",
            correlation_id=correlation_id,
        )
        ch.basic_publish(
            exchange=EXCHANGE,
            routing_key=reply_type,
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
    channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=LIST_QUERY)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for crew queries...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
