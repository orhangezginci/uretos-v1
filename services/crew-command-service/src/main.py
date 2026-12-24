"""
crew-command-service

Skeleton: connects to system-postgres and RabbitMQ and declares its queue.
Command handlers (and their routing key bindings) follow in the next step.
"""
from __future__ import annotations

import logging
import os

import pika

from db import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("crew-command-service")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
QUEUE_NAME = "crew_command_queue"


def callback(ch, method, properties, body):
    log.warning("No handler yet for routing key '%s' - message discarded", method.routing_key)
    ch.basic_ack(delivery_tag=method.delivery_tag)


def main():
    log.info("Checking system database...")
    init_db()

    log.info("Starting crew-command-service consumer...")
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()

    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.queue_declare(queue=QUEUE_NAME, durable=True)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE_NAME, on_message_callback=callback)

    log.info("Waiting for crew commands...")
    channel.start_consuming()


if __name__ == "__main__":
    main()
