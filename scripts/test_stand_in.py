"""
Stands in for tenant-provisioning-service, which needs Docker, and timescale-query-service, which needs a
TimescaleDB. Started by test_users.sh inside its throwaway network.
"""
import json
import os

import pika

from cloudevents import build_envelope

channel = pika.BlockingConnection(pika.URLParameters(os.environ["RABBITMQ_URL"])).channel()
channel.exchange_declare("uretos.events", "topic", durable=True)
queue = channel.queue_declare("", exclusive=True).method.queue
for key in ("uretos.tenant.command.create", "uretos.timescale.query.*"):
    channel.queue_bind(queue, "uretos.events", key)


def answer(_ch, _method, properties, body):
    message = json.loads(body)
    tenant_id = message["data"].get("tenant_id")

    def send(exchange, key, kind, data):
        envelope = build_envelope(kind, "test/stand-in", data, tenant_id, "event", message["correlationid"])
        channel.basic_publish(exchange, key, json.dumps(envelope).encode(),
                              pika.BasicProperties(correlation_id=properties.correlation_id))

    if message["type"].startswith("uretos.timescale.query."):  # says for which customer it was asked
        send("", properties.reply_to, message["type"] + ".result", {"history": [{"customer": tenant_id}], "periods": []})
    elif tenant_id == "system":
        send("uretos.events", "uretos.tenant.event.provisioning_failed", "uretos.tenant.event.provisioning_failed",
             {"tenant_id": tenant_id, "reason": "'system' is reserved."})
    else:
        send("uretos.events", "uretos.tenant.event.provisioned", "uretos.tenant.event.provisioned", {
            "tenant_id": tenant_id,
            "postgres": {"internal_host": os.environ["DB_HOST"], "port": 5432, "user": "postgres", "password": "test", "database": tenant_id.replace("-", "_")},
            "redis": {"internal_host": "none", "port": 6379},
            "rabbitmq": {"vhost": "none", "user": "none", "password": "geheim-broker"}})


channel.basic_consume(queue, answer, auto_ack=True)
channel.start_consuming()
