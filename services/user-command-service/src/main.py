"""
user-command-service

Consumes user commands from uretos.events, writes the users and publishes the result event:

  uretos.user.command.create               data: email, name, role, password_hash
  uretos.user.command.create_first_admin   data: email, name, password_hash; only while there are no users
  uretos.user.command.update               data: user_id + any of email, name, role, status
  uretos.user.command.set_password         data: user_id, password_hash, must_change_password [, keep_session_id]
  uretos.user.command.delete               data: user_id
  uretos.user.command.start_session        data: user_id, secret_hash, expires_at [, workplace_id]
  uretos.user.command.end_session          data: secret_hash

A new password, blocking and deleting end the sessions of the user.

The envelope's tenantid decides where: a customer's tenant DB, or system_db for the reserved
id 'system' (super_admin). Passwords are hashed by the sender, plain text never travels over
RabbitMQ. No result event and no log line contains the hash.
"""
from __future__ import annotations

import json
import logging
import os

import pika

from cloudevents import build_envelope, loads
from db import (archive_user, create_first_admin, create_user, end_session, init_db, set_password, start_session,
                update_user)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("user-command-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
QUEUE_NAME = "user_command_queue"
SOURCE = "uretos/services/user-command-service"


# command -> (db function, success event, failure event)
COMMANDS = {
    "uretos.user.command.create": (create_user, "uretos.user.event.created", "uretos.user.event.create_failed"),
    "uretos.user.command.create_first_admin": (
        create_first_admin, "uretos.user.event.first_admin_created", "uretos.user.event.create_first_admin_failed"),
    "uretos.user.command.update": (update_user, "uretos.user.event.updated", "uretos.user.event.update_failed"),
    "uretos.user.command.set_password": (
        set_password, "uretos.user.event.password_set", "uretos.user.event.set_password_failed"),
    "uretos.user.command.delete": (archive_user, "uretos.user.event.deleted", "uretos.user.event.delete_failed"),
    "uretos.user.command.start_session": (
        start_session, "uretos.user.event.session_started", "uretos.user.event.start_session_failed"),
    "uretos.user.command.end_session": (
        end_session, "uretos.user.event.session_ended", "uretos.user.event.end_session_failed"),
}
WITHOUT_USER_ID = (create_user, create_first_admin, end_session)


def run_command(command: str, tenant_id: str, data: dict) -> tuple[str, dict]:
    """Executes one command. -> (event type, event data)."""
    function, success_type, failure_type = COMMANDS[command]
    fields = dict(data)
    failure_data = {"tenant_id": tenant_id}

    if function in WITHOUT_USER_ID:
        result, reason, code = function(tenant_id, fields)
    else:
        user_id = failure_data["user_id"] = fields.pop("user_id", None)
        if isinstance(user_id, str) and user_id:
            result, reason, code = function(tenant_id, user_id, fields)
        else:
            result, reason, code = None, "'user_id' is required.", "invalid_user"

    if reason:
        log.info("%s rejected for '%s': [%s] %s", command, tenant_id, code, reason)
        return failure_type, {**failure_data, "reason": reason, "error_code": code}
    log.info("%s done for user %s of '%s'", command, next(iter(result.values()))["user_id"], tenant_id)
    return success_type, {"tenant_id": tenant_id, **result}


def callback(ch, method, properties, body):
    try:
        # Validated: a message without tenantid must never end up as 'system'.
        envelope = loads(body)
        tenant_id, correlation_id = envelope["tenantid"], envelope["correlationid"]
        event_type, event_data = run_command(method.routing_key, tenant_id, envelope["data"])
        result = build_envelope(
            event_type=event_type,
            source=SOURCE,
            data=event_data,
            tenant_id=tenant_id,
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
        log.error("Error processing a user command message: %s", type(e).__name__)
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def main():
    log.info("Preparing system database...")
    init_db()

    log.info("Starting user-command-service consumer...")
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()

    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.queue_declare(queue=QUEUE_NAME, durable=True)
    for command in COMMANDS:
        channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=command)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for user commands...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
