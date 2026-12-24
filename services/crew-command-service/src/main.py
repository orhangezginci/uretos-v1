"""
crew-command-service

Consumes crew commands from uretos.events, writes to the tenant DB and publishes the result event.
"""
from __future__ import annotations

import json
import logging
import os

import pika

from cloudevents import build_envelope
from db import create_crew_member, init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("crew-command-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
QUEUE_NAME = "crew_command_queue"


SOURCE = "uretos/services/crew-command-service"

CREATE_COMMAND = "uretos.crew.command.create"
CREATED_EVENT = "uretos.crew.event.created"
CREATE_FAILED_EVENT = "uretos.crew.event.create_failed"


def publish_event(ch, event_type: str, data: dict, tenant_id: str, correlation_id):
    envelope = build_envelope(
        event_type=event_type,
        source=SOURCE,
        data=data,
        tenant_id=tenant_id,
        messagetype="event",
        correlation_id=correlation_id,
    )
    ch.basic_publish(
        exchange=EXCHANGE,
        routing_key=event_type,
        body=json.dumps(envelope).encode("utf-8"),
        properties=pika.BasicProperties(content_type="application/json", correlation_id=correlation_id),
    )


def callback(ch, method, properties, body):
    try:
        envelope = json.loads(body)
        correlation_id = envelope.get("correlationid")
        tenant_id = envelope.get("tenantid", "system")

        member, error_reason, error_code = create_crew_member(tenant_id, envelope.get("data", {}))

        if error_reason:
            log.info("Create rejected for tenant '%s': [%s] %s", tenant_id, error_code, error_reason)
            publish_event(
                ch, CREATE_FAILED_EVENT,
                {"tenant_id": tenant_id, "reason": error_reason, "error_code": error_code},
                tenant_id, correlation_id,
            )
        else:
            log.info("Created crew member %s for tenant '%s'", member["member_id"], tenant_id)
            publish_event(ch, CREATED_EVENT, {"tenant_id": tenant_id, "member": member}, tenant_id, correlation_id)

        ch.basic_ack(delivery_tag=method.delivery_tag)

    except Exception:
        log.exception("Error processing crew command message")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def main():
    log.info("Checking system database...")
    init_db()

    log.info("Starting crew-command-service consumer...")
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()

    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.queue_declare(queue=QUEUE_NAME, durable=True)

    channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=CREATE_COMMAND)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for crew commands...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
