"""
user-query-service

Answers user queries via Direct-Reply-To, like crew-query-service:

  uretos.user.query.list          data: {"tenant_id": ...}               -> {"users": [...]}
  uretos.user.query.credentials   data: {"tenant_id": ..., "email": ...} -> {"user": {...} | null}
  uretos.user.query.session       data: {"tenant_id": ..., "secret_hash": ...} -> {"session": {...} | null}

tenant_id 'system' means the super_admin accounts. Only the credentials reply contains the password
hash. It is meant for the login check and must never be passed on to a client. Errors are reported
inside the '<query_type>.result' reply ("error_code" + "error").
"""
from __future__ import annotations

import json
import logging
import os

import pika

from cloudevents import build_envelope
from db import TenantNotFound, read_credentials, read_session, read_users

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("user-query-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
QUEUE_NAME = "user_query_queue"
SOURCE = "uretos/services/user-query-service"

QUERY_LIST = "uretos.user.query.list"
QUERY_CREDENTIALS = "uretos.user.query.credentials"
QUERY_SESSION = "uretos.user.query.session"

# query -> what the reply holds if there is nothing to report
EMPTY = {QUERY_LIST: {"users": []}, QUERY_CREDENTIALS: {"user": None}, QUERY_SESSION: {"session": None}}


def run_query(event_type: str, data: dict) -> dict:
    """-> the reply data; on failure empty, with "error_code" and "error"."""
    def failed(code: str, error: str) -> dict:
        return {**EMPTY.get(event_type, {}), "error_code": code, "error": error}

    if event_type not in EMPTY:
        return failed("unsupported_query", f"Unsupported query '{event_type}'")
    tenant_id = data.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id:
        return failed("tenant_required", "tenant_id is required")

    try:
        if event_type == QUERY_LIST:
            return {"users": read_users(tenant_id)}
        if event_type == QUERY_SESSION:
            secret_hash = data.get("secret_hash")
            if not isinstance(secret_hash, str) or not secret_hash:
                return failed("secret_hash_required", "secret_hash is required")
            return {"session": read_session(tenant_id, secret_hash)}
        email = data.get("email")
        if not isinstance(email, str) or not email.strip():
            return failed("email_required", "email is required")
        return {"user": read_credentials(tenant_id, email)}
    except TenantNotFound as e:
        return failed("tenant_not_found", str(e))
    except Exception:
        log.exception("%s failed for '%s'", event_type, tenant_id)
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

    except Exception as e:
        # Only the type: an error message could repeat the content of the reply.
        log.error("Error processing a user query message: %s", type(e).__name__)
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def main():
    log.info("Starting user-query-service consumer...")
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()

    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.queue_declare(queue=QUEUE_NAME, durable=True)
    for query in EMPTY:
        channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=query)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for user queries...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
