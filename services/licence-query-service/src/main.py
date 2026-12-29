"""
licence-query-service

Answers licence queries via Direct-Reply-To, like crew-query-service:

  uretos.licence.query.list        data: {}                    -> {"licences": [...]}, all customers
  uretos.licence.query.get         data: {"tenant_id": ...}    -> {"licence": {...} | null}
  uretos.licence.query.workplace   data: {"secret_hash": ...}  -> {"workplace": {...} | null}

`workplace` tells which customer an activated PC belongs to. No reply contains a hash. Errors are
reported inside the '<query_type>.result' reply ("error_code" + "error").
"""
from __future__ import annotations

import json
import logging
import os

import pika

from cloudevents import build_envelope
from db import read_licences, read_workplace

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("licence-query-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
QUEUE_NAME = "licence_query_queue"
SOURCE = "uretos/services/licence-query-service"

QUERY_LIST = "uretos.licence.query.list"
QUERY_GET = "uretos.licence.query.get"
QUERY_WORKPLACE = "uretos.licence.query.workplace"

# query -> what the reply holds if there is nothing to report
EMPTY = {QUERY_LIST: {"licences": []}, QUERY_GET: {"licence": None}, QUERY_WORKPLACE: {"workplace": None}}


def run_query(event_type: str, data: dict) -> dict:
    """-> the reply data; on failure empty, with "error_code" and "error"."""
    def failed(code: str, error: str) -> dict:
        return {**EMPTY.get(event_type, {}), "error_code": code, "error": error}

    try:
        if event_type == QUERY_LIST:
            return {"licences": read_licences()}

        if event_type == QUERY_GET:
            tenant_id = data.get("tenant_id")
            if not isinstance(tenant_id, str) or not tenant_id:
                return failed("tenant_required", "tenant_id is required")
            licences = read_licences(tenant_id)
            return {"licence": licences[0] if licences else None}

        if event_type == QUERY_WORKPLACE:
            secret_hash = data.get("secret_hash")
            if not isinstance(secret_hash, str) or not secret_hash:
                return failed("secret_hash_required", "secret_hash is required")
            return {"workplace": read_workplace(secret_hash)}

        return failed("unsupported_query", f"Unsupported query '{event_type}'")
    except Exception:
        log.exception("%s failed", event_type)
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
        log.error("Error processing a licence query message: %s", type(e).__name__)
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def main():
    log.info("Starting licence-query-service consumer...")
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()

    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.queue_declare(queue=QUEUE_NAME, durable=True)
    for query in EMPTY:
        channel.queue_bind(queue=QUEUE_NAME, exchange=EXCHANGE, routing_key=query)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for licence queries...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
