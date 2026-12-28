"""
timescale-writer-service

Consumes machine status and telemetry events from RabbitMQ and writes them
into the respective per-tenant TimescaleDB hypertable.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime

import pika

from cloudevents import loads
from db import TenantNotFound, insert_telemetry, insert_machine_state

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("timescale-writer-service")

RABBITMQ_URL = os.environ.get(
    "RABBITMQ_URL", "amqp://uretos_system:uretos_system_dev_pass@rabbitmq:5672/"
)
EXCHANGE = "uretos.events"
QUEUE_NAME = "timescale_writer_queue"
STATUS_EVENT = "uretos.machine.event.status_changed"
TELEMETRY_EVENT = "uretos.machine.event.telemetry_updated"


class InvalidEvent(ValueError):
    """Event ohne die nötigen Angaben: verwerfen."""


def handle_status(tenant_id: str, machine_id: str, at: datetime, data: dict) -> None:
    status = data.get("status")
    if not status:
        raise InvalidEvent("missing status")
    log.info("Received status event for machine_id=%s tenant_id=%s status=%s", machine_id, tenant_id, status)
    insert_machine_state(tenant_id, machine_id, status, data.get("error_code"), at)


def handle_telemetry(tenant_id: str, machine_id: str, at: datetime, data: dict) -> None:
    telemetry_data = data.get("telemetry") or {}
    log.info("Received telemetry event for machine_id=%s tenant_id=%s", machine_id, tenant_id)

    insert_telemetry(
        tenant_id=tenant_id,
        machine_id=machine_id,
        at=at,
        temperature=telemetry_data.get("temperature"),
        parts_produced=telemetry_data.get("parts_produced"),
        spindle_rotating=telemetry_data.get("spindle_rotating"),
        operation_hours=telemetry_data.get("operation_hours"),
        power_on_hours=telemetry_data.get("power_on_hours"),
        machinery_item_state=telemetry_data.get("machinery_item_state"),
        machinery_operation_mode=telemetry_data.get("machinery_operation_mode"),
    )

    # Status aus Telemetrie in machine_states speichern (Dedup erfolgt in insert_machine_state)
    if telemetry_data.get("status"):
        insert_machine_state(tenant_id, machine_id, telemetry_data["status"], telemetry_data.get("error_code"), at)


HANDLERS = {
    STATUS_EVENT: handle_status,
    TELEMETRY_EVENT: handle_telemetry,
}


def callback(ch, method, properties, body):
    """Einziger Consumer der Queue: bei mehreren verteilt RabbitMQ die Events reihum, ohne auf den Typ zu achten."""
    try:
        envelope = loads(body)
        handler = HANDLERS.get(envelope["type"])
        if handler is None:
            raise InvalidEvent(f"unsupported type '{envelope['type']}'")

        data = envelope.get("data", {})
        tenant_id = envelope.get("tenantid") or data.get("tenant_id")
        machine_id = data.get("machine_id") or envelope.get("subject")
        if not tenant_id or not machine_id:
            raise InvalidEvent("missing tenant_id or machine_id")

        # Zeit des Events, nicht des Speicherns: sonst verfälscht ein Rückstau in der Queue die Historie
        handler(tenant_id, machine_id, datetime.fromisoformat(envelope["time"]), data)
        ch.basic_ack(delivery_tag=method.delivery_tag)

    except InvalidEvent as exc:
        log.error("Invalid event payload - %s. Dropping.", exc)
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
    except TenantNotFound as exc:
        log.error("Tenant not found: %s. Dropping event.", exc)
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
    except Exception:
        log.exception("Error processing machine event")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def main():
    log.info("Starting timescale-writer-service consumer...")
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()

    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.queue_declare(queue=QUEUE_NAME, durable=True)
    for event_type in HANDLERS:
        channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=event_type)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for machine events on %s...", ", ".join(HANDLERS))
    try:
        channel.start_consuming()
    except KeyboardInterrupt:
        channel.stop_consuming()
    connection.close()


if __name__ == "__main__":
    main()