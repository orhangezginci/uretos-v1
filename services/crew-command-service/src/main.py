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
from db import (archive_crew_member, assign_member, create_crew_member, init_db,
                set_machine_requirement, unassign_member, update_crew_member)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("crew-command-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
QUEUE_NAME = "crew_command_queue"


SOURCE = "uretos/services/crew-command-service"

CREATE_COMMAND = "uretos.crew.command.create"
CREATED_EVENT = "uretos.crew.event.created"
CREATE_FAILED_EVENT = "uretos.crew.event.create_failed"
UPDATE_COMMAND = "uretos.crew.command.update"
UPDATED_EVENT = "uretos.crew.event.updated"
UPDATE_FAILED_EVENT = "uretos.crew.event.update_failed"
DELETE_COMMAND = "uretos.crew.command.delete"
DELETED_EVENT = "uretos.crew.event.deleted"
DELETE_FAILED_EVENT = "uretos.crew.event.delete_failed"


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


# command -> (db function, id fields, further fields, success event, failure event)
ASSIGNMENT_COMMANDS = {
    "uretos.crew.command.assign": (
        assign_member, ("member_id", "machine_id"), (),
        "uretos.crew.event.assigned", "uretos.crew.event.assign_failed"),
    "uretos.crew.command.unassign": (
        unassign_member, ("member_id", "machine_id"), (),
        "uretos.crew.event.unassigned", "uretos.crew.event.unassign_failed"),
    "uretos.crew.command.set_requirement": (
        set_machine_requirement, ("machine_id",), ("min_clearance_level",),
        "uretos.crew.event.requirement_set", "uretos.crew.event.set_requirement_failed"),
}


def run_assignment_command(routing_key: str, tenant_id: str, data: dict) -> tuple[str, dict]:
    function, id_fields, other_fields, success_type, failure_type = ASSIGNMENT_COMMANDS[routing_key]
    fields = {name: data.get(name) for name in id_fields + other_fields}

    missing = [name for name in id_fields if not isinstance(fields[name], str) or not fields[name]]
    if missing:
        result, reason, code = None, f"Missing: {', '.join(missing)}", "invalid_assignment"
    else:
        result, reason, code = function(tenant_id, *fields.values())

    if reason:
        log.info("%s rejected for tenant '%s': [%s] %s", routing_key, tenant_id, code, reason)
        return failure_type, {"tenant_id": tenant_id, **fields, "reason": reason, "error_code": code}
    log.info("%s done for tenant '%s': %s", routing_key, tenant_id, result)
    return success_type, {"tenant_id": tenant_id, **result}


def run_command(routing_key: str, tenant_id: str, data: dict) -> tuple[str, dict]:
    """Executes one command. -> (event type, event data)."""
    if routing_key in ASSIGNMENT_COMMANDS:
        return run_assignment_command(routing_key, tenant_id, data)
    if routing_key == UPDATE_COMMAND:
        changes = dict(data)
        member_id = changes.pop("member_id", None)
        if isinstance(member_id, str) and member_id:
            member, reason, code = update_crew_member(tenant_id, member_id, changes)
        else:
            member, reason, code = None, "'member_id' is required.", "invalid_crew_member"
        success_type, failure_type = UPDATED_EVENT, UPDATE_FAILED_EVENT
        failure_data = {"tenant_id": tenant_id, "member_id": member_id}
    elif routing_key == DELETE_COMMAND:
        member_id = data.get("member_id")
        if isinstance(member_id, str) and member_id:
            member, reason, code = archive_crew_member(tenant_id, member_id)
        else:
            member, reason, code = None, "'member_id' is required.", "invalid_crew_member"
        success_type, failure_type = DELETED_EVENT, DELETE_FAILED_EVENT
        failure_data = {"tenant_id": tenant_id, "member_id": member_id}
    else:
        member, reason, code = create_crew_member(tenant_id, data)
        success_type, failure_type = CREATED_EVENT, CREATE_FAILED_EVENT
        failure_data = {"tenant_id": tenant_id}

    if reason:
        log.info("%s rejected for tenant '%s': [%s] %s", routing_key, tenant_id, code, reason)
        return failure_type, {**failure_data, "reason": reason, "error_code": code}
    log.info("%s done for crew member %s of tenant '%s'", routing_key, member["member_id"], tenant_id)
    return success_type, {"tenant_id": tenant_id, "member": member}


def callback(ch, method, properties, body):
    try:
        envelope = json.loads(body)
        tenant_id = envelope.get("tenantid", "system")
        event_type, event_data = run_command(method.routing_key, tenant_id, envelope.get("data", {}))
        publish_event(ch, event_type, event_data, tenant_id, envelope.get("correlationid"))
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
    channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=UPDATE_COMMAND)
    channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=DELETE_COMMAND)
    for command in ASSIGNMENT_COMMANDS:
        channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=command)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for crew commands...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
