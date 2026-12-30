"""
shopfloor-bff-api

Backend-for-Frontend (BFF) für das uretOS Shopfloor 3D Cockpit & Stream.
Liefert per REST und SSE Stammdaten, Status-Updates und Live-Telemetrie
der Connector-Boxen und zugewiesenen Maschinen. Die Anmeldung prüft Traefik, der Kunde steht in X-Uretos-Tenant.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pika
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sse_starlette.sse import EventSourceResponse

from cloudevents import build_envelope

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("shopfloor-bff-api")

RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://uretos:uretos_dev_pass@rabbitmq:5672/")
EXCHANGE = "uretos.events"
STATUS_EVENT = "uretos.machine.event.status_changed"
TELEMETRY_EVENT = "uretos.machine.event.telemetry"
BOX_STATUS_EVENT = "uretos.connectorbox.event.status_reported"
CREW_EVENT_PREFIX = "uretos.crew.event."
TELEMETRY_QUERY = "uretos.timescale.query.telemetry"
STATUS_QUERY = "uretos.timescale.query.history"

MAX_MACHINES_PER_BOX = int(os.environ.get("MAX_MACHINES_PER_BOX", "5"))
BOX_ONLINE_SECONDS = int(os.environ.get("BOX_ONLINE_SECONDS", "150"))
# So lange ohne Telemetrie gilt eine Maschine als offline. Gesendet wird etwa alle 6 s, mit Lücken bis gut 30 s.
MACHINE_OFFLINE_SECONDS = float(os.environ.get("MACHINE_OFFLINE_SECONDS", "90"))

MACHINE_STATUSES = ("ok", "warning", "error")


# -----------------------------------------------------------------------------
# In-Memory Caching & Broadcast Queues
# -----------------------------------------------------------------------------

class StatusCache:
    """In-Memory Cache für den letzten bekannten Maschinenstatus."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[tuple[str, str], dict] = {}

    def set(self, tenant_id: str, machine_id: str, status: str, error_code: str | None, at: str | None) -> None:
        with self._lock:
            self._data[(tenant_id, machine_id)] = {"status": status, "error_code": error_code, "at": at}

    def get(self, tenant_id: str, machine_id: str) -> dict | None:
        with self._lock:
            entry = self._data.get((tenant_id, machine_id))
            return dict(entry) if entry else None

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


class TelemetryCache:
    """In-Memory Cache für die neuesten Telemetriedaten pro Maschine (z. B. Temperatur)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[tuple[str, str], dict] = {}

    def set(self, tenant_id: str, machine_id: str, telemetry: dict) -> None:
        with self._lock:
            self._data[(tenant_id, machine_id)] = {
                "telemetry": telemetry,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }

    def get(self, tenant_id: str, machine_id: str) -> dict | None:
        with self._lock:
            entry = self._data.get((tenant_id, machine_id))
            return dict(entry) if entry else None


class BoxStatusCache:
    """Letzter gemeldeter Status je Box, für Boxen, die einen Heartbeat senden."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, tuple[str, float]] = {}

    def set(self, hardware_id: str, status: str) -> None:
        with self._lock:
            self._data[hardware_id] = (status, time.monotonic())

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            now = time.monotonic()
            return {hw: {"status": status, "age_seconds": now - at} for hw, (status, at) in self._data.items()}


class EventFeed:
    """Seit wann die BFF ohne Unterbrechung Events empfängt (None = keine Verbindung zu RabbitMQ)."""

    def __init__(self) -> None:
        self.connected_since: datetime | None = None


status_cache = StatusCache()
telemetry_cache = TelemetryCache()
box_status_cache = BoxStatusCache()
event_feed = EventFeed()

# Thread-safe Liste für aktive SSE-Client-Warteschlangen
client_queues: list[tuple[str, asyncio.Queue]] = []
client_queues_lock = threading.Lock()


def broadcast_event(event_type: str, data: dict) -> None:
    """Sendet ein Event an alle verbundenen SSE-Clients desselben Tenants."""
    payload = json.dumps({"type": event_type, "data": data})
    with client_queues_lock:
        for tenant_id, q in client_queues:
            if tenant_id != data.get("tenant_id"):
                continue
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass


# -----------------------------------------------------------------------------
# RabbitMQ Event-Consumer
# -----------------------------------------------------------------------------

def handle_status_event(envelope: dict) -> None:
    data = envelope.get("data") or {}
    tenant_id = envelope.get("tenantid") or data.get("tenant_id")
    machine_id = data.get("machine_id")
    status = data.get("status")
    if tenant_id and machine_id and status in MACHINE_STATUSES:
        status_cache.set(tenant_id, machine_id, status, data.get("error_code"), data.get("timestamp"))
        broadcast_event(
            "status_update",
            {
                "tenant_id": tenant_id,
                "machine_id": machine_id,
                "status": status,
                "error_code": data.get("error_code"),
                "timestamp": data.get("timestamp") or datetime.now(timezone.utc).isoformat(),
            },
        )


def handle_telemetry_event(envelope: dict) -> None:
    data = envelope.get("data") or {}
    tenant_id = envelope.get("tenantid") or data.get("tenant_id")
    machine_id = data.get("machine_id")
    incoming = data.get("telemetry") or data
    if tenant_id and machine_id:
        existing = telemetry_cache.get(tenant_id, machine_id)
        merged = dict(existing["telemetry"]) if existing and existing.get("telemetry") else {}
        merged.update(incoming)
        telemetry_cache.set(tenant_id, machine_id, merged)
        broadcast_event(
            "telemetry_update",
            {
                "tenant_id": tenant_id,
                "machine_id": machine_id,
                "telemetry": incoming,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )


def handle_crew_event(envelope: dict, routing_key: str) -> None:
    """Leitet Crew-Änderungen weiter; `event` nennt die Änderung, z. B. created, updated oder deleted."""
    event = routing_key.removeprefix(CREW_EVENT_PREFIX)
    if event.endswith("_failed"):
        return  # nichts geändert, der Aufrufer bekommt den Fehler von der crew-api
    data = envelope.get("data") or {}
    tenant_id = envelope.get("tenantid") or data.get("tenant_id")
    broadcast_event("crew_event", {**data, "tenant_id": tenant_id, "event": event})


def handle_box_status_event(envelope: dict) -> None:
    data = envelope.get("data") or {}
    if data.get("hardware_id") and data.get("status"):
        box_status_cache.set(data["hardware_id"], data["status"])


def _consume_events(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
            channel = connection.channel()
            channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
            queue = channel.queue_declare(queue="", exclusive=True).method.queue

            # Höre auf Maschinen-Events, Crew-Events und den Status der Boxen
            channel.queue_bind(queue=queue, exchange=EXCHANGE, routing_key="uretos.machine.event.#")
            channel.queue_bind(queue=queue, exchange=EXCHANGE, routing_key="uretos.crew.event.#")
            channel.queue_bind(queue=queue, exchange=EXCHANGE, routing_key=BOX_STATUS_EVENT)
            # Statuswechsel während der Unterbrechung sind verloren: dann gilt der Status aus der Telemetrie
            status_cache.clear()
            event_feed.connected_since = datetime.now(timezone.utc)
            log.info("BFF Event-Consumer mit RabbitMQ verbunden (uretos.machine.event.#, uretos.crew.event.#)")

            for method, _props, body in channel.consume(queue, auto_ack=True, inactivity_timeout=1):
                if stop.is_set():
                    break
                if body is None:
                    continue
                try:
                    envelope = json.loads(body)
                    routing_key = method.routing_key
                    if routing_key == STATUS_EVENT:
                        handle_status_event(envelope)
                    elif routing_key == TELEMETRY_EVENT or "telemetry" in routing_key:
                        handle_telemetry_event(envelope)
                    elif routing_key.startswith(CREW_EVENT_PREFIX):
                        handle_crew_event(envelope, routing_key)
                    elif routing_key == BOX_STATUS_EVENT:
                        handle_box_status_event(envelope)
                except Exception:
                    log.exception("Fehler beim Verarbeiten des Events in der BFF")
            connection.close()
        except Exception as exc:
            event_feed.connected_since = None
            log.warning("BFF Event-Consumer Verbindung verloren (%s) - Reconnect in 5s", exc)
            stop.wait(5)


def query_telemetry_rpc(tenant_id: str, machine_id: str, limit: int = 50) -> dict:
    """Fragt die Telemetrie-Historie vom timescale-query-service via Direct-Reply-To RPC ab."""
    correlation_id = str(uuid.uuid4())
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)

    result_queue = channel.queue_declare(queue="", exclusive=True)
    callback_queue = result_queue.method.queue

    envelope_out = {
        "specversion": "1.0",
        "id": str(uuid.uuid4()),
        "source": "uretos/services/shopfloor-bff-api",
        "type": TELEMETRY_QUERY,
        "datacontenttype": "application/json",
        "time": datetime.now(timezone.utc).isoformat(),
        "correlationid": correlation_id,
        "messagetype": "query",
        "tenantid": tenant_id,
        "data": {"tenant_id": tenant_id, "machine_id": machine_id, "limit": limit},
    }

    result_holder = {}

    def on_response(ch, method, properties, body):
        if properties.correlation_id == correlation_id:
            result_holder["envelope"] = json.loads(body)
            ch.stop_consuming()

    channel.basic_consume(queue=callback_queue, on_message_callback=on_response, auto_ack=True)
    channel.basic_publish(
        exchange=EXCHANGE,
        routing_key=TELEMETRY_QUERY,
        properties=pika.BasicProperties(
            reply_to=callback_queue,
            correlation_id=correlation_id,
            content_type="application/json",
        ),
        body=json.dumps(envelope_out).encode("utf-8"),
    )

    connection.process_data_events(time_limit=30)
    connection.close()

    envelope = result_holder.get("envelope")
    if not envelope:
        return {"history": [], "error_code": "timeout", "error": "Query timed out"}
    return envelope.get("data", {"history": []})


def query_status_rpc(tenant_id: str, machine_id: str, limit: int = 100, hours: int | None = None) -> dict:
    """Fragt die Status-Historie vom timescale-query-service via Direct-Reply-To RPC ab."""
    correlation_id = str(uuid.uuid4())
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    channel = connection.channel()
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)

    result_queue = channel.queue_declare(queue="", exclusive=True)
    callback_queue = result_queue.method.queue

    envelope_out = {
        "specversion": "1.0",
        "id": str(uuid.uuid4()),
        "source": "uretos/services/shopfloor-bff-api",
        "type": STATUS_QUERY,
        "datacontenttype": "application/json",
        "time": datetime.now(timezone.utc).isoformat(),
        "correlationid": correlation_id,
        "messagetype": "query",
        "tenantid": tenant_id,
        "data": {"tenant_id": tenant_id, "machine_id": machine_id, "limit": limit, "hours": hours},
    }

    result_holder = {}

    def on_response(ch, method, properties, body):
        if properties.correlation_id == correlation_id:
            result_holder["envelope"] = json.loads(body)
            ch.stop_consuming()

    channel.basic_consume(queue=callback_queue, on_message_callback=on_response, auto_ack=True)
    channel.basic_publish(
        exchange=EXCHANGE,
        routing_key=STATUS_QUERY,
        properties=pika.BasicProperties(
            reply_to=callback_queue,
            correlation_id=correlation_id,
            content_type="application/json",
        ),
        body=json.dumps(envelope_out).encode("utf-8"),
    )

    connection.process_data_events(time_limit=30)
    connection.close()

    envelope = result_holder.get("envelope")
    if not envelope:
        return {"history": [], "error_code": "timeout", "error": "Query timed out"}
    return envelope.get("data", {"history": []})


# -----------------------------------------------------------------------------
# Übersicht
# -----------------------------------------------------------------------------

def _as_dict(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _first(*values):
    for v in values:
        if v not in (None, ""):
            return v
    return None


def normalize_machine(entry: dict) -> dict:
    meta = _as_dict(entry.get("metadata") or entry.get("metadata_json") or entry.get("meta"))
    machine_id = _first(entry.get("machine_id"), meta.get("machine_id"))
    return {
        "machine_id": machine_id,
        "name": _first(entry.get("name"), meta.get("name"), machine_id),
        "manufacturer": _first(entry.get("manufacturer"), meta.get("manufacturer")),
        "model": _first(entry.get("model"), meta.get("model")),
        "serial_number": _first(entry.get("serial_number"), meta.get("serial_number"), meta.get("serial")),
        "machine_type": _first(entry.get("machine_type"), meta.get("machine_type")),
        "endpoint_url": _first(entry.get("endpoint_url"), meta.get("endpoint_url")),
        "_box": _first(entry.get("box_id"), entry.get("hardware_id")),
    }


def _resolve_box_online(box: dict, st: dict, assigned_machines: list[dict]) -> tuple[bool, str | None, int | None]:
    age = st.get("age_seconds")
    if age is not None:
        online = age < BOX_ONLINE_SECONDS
        return online, st.get("status") if online else None, round(age)

    # Boxen ohne Heartbeat
    has_live_data = any(m.get("telemetry") is not None for m in assigned_machines)
    if box.get("status") == "paired" and (len(assigned_machines) > 0 or has_live_data):
        return True, st.get("status") or "active", None

    return False, None, None


def machine_online(last_seen_at: str | None, feed_since: datetime | None, now: datetime) -> bool | None:
    """
    True, solange Telemetrie kommt, False nach MACHINE_OFFLINE_SECONDS ohne. None = nicht zu beurteilen: ohne
    Verbindung zu RabbitMQ, oder kurz nach dem Verbinden, fehlt die Telemetrie nicht wegen der Maschine.
    """
    if last_seen_at and (now - datetime.fromisoformat(last_seen_at)).total_seconds() < MACHINE_OFFLINE_SECONDS:
        return True
    if feed_since is None or (now - feed_since).total_seconds() < MACHINE_OFFLINE_SECONDS:
        return None
    return False


def last_reported_status(cached_status: dict | None, telemetry: dict | None) -> dict:
    """Letzter Status der Maschine. Statuswechsel fehlen nach einem Neustart, dann hilft die Telemetrie; sonst None."""
    if cached_status:
        return {"status": cached_status["status"], "error_code": cached_status["error_code"], "status_at": cached_status["at"]}
    status = (telemetry or {}).get("status")
    if status not in MACHINE_STATUSES:
        return {"status": None, "error_code": None, "status_at": None}
    return {"status": status, "error_code": telemetry.get("error_code"), "status_at": None}


def build_overview(
    tenant_id: str,
    boxes: list,
    machines: list,
    box_status: dict | None,
    cache: StatusCache,
    tel_cache: TelemetryCache,
    feed: EventFeed,
) -> dict:
    now = datetime.now(timezone.utc)
    boxes = [b for b in (boxes or []) if isinstance(b, dict)]
    normalized = [normalize_machine(m) for m in (machines or []) if isinstance(m, dict)]

    if any("tenant_id" in b for b in boxes):
        boxes = [b for b in boxes if b.get("tenant_id") == tenant_id]
    else:
        referenced = {str(m["_box"]) for m in normalized if m["_box"]}
        boxes = [b for b in boxes if str(b.get("box_id")) in referenced or str(b.get("hardware_id")) in referenced]

    views: list[dict] = []
    by_key: dict[str, dict] = {}
    box_raw_by_hw: dict[str, dict] = {}
    status_map = box_status if isinstance(box_status, dict) else {}

    for b in boxes:
        hardware_id = b.get("hardware_id") or str(b.get("box_id"))
        view = {
            "box_id": b.get("box_id"),
            "hardware_id": hardware_id,
            "pairing_status": b.get("status"),
            "online": False,
            "activity": None,
            "last_seen_seconds": None,
            "machine_limit": MAX_MACHINES_PER_BOX,
            "machines": [],
        }
        views.append(view)
        box_raw_by_hw[hardware_id] = b
        for key in (b.get("box_id"), b.get("hardware_id")):
            if key:
                by_key[str(key)] = view

    unassigned: list[dict] = []
    for m in normalized:
        box_key = m.pop("_box")
        cached_status = cache.get(tenant_id, m["machine_id"]) if m["machine_id"] else None
        cached_telemetry = tel_cache.get(tenant_id, m["machine_id"]) if m["machine_id"] else None

        m["telemetry"] = cached_telemetry["telemetry"] if cached_telemetry else None
        m.update(last_reported_status(cached_status, m["telemetry"]))
        m["last_seen_at"] = cached_telemetry["updated_at"] if cached_telemetry else None
        m["online"] = machine_online(m["last_seen_at"], feed.connected_since, now)

        target = by_key.get(str(box_key)) if box_key else None
        (target["machines"] if target else unassigned).append(m)

    for view in views:
        hw = view["hardware_id"]
        st = status_map.get(hw) or status_map.get(str(view.get("box_id"))) or {}
        online, activity, last_seen = _resolve_box_online(box_raw_by_hw[hw], st, view["machines"])
        view["online"] = online
        view["activity"] = activity
        view["last_seen_seconds"] = last_seen
        view["machines"].sort(key=lambda m: (m["name"] or ""))

    views.sort(key=lambda v: v["hardware_id"])
    return {
        "tenant_id": tenant_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "box_count": len(views),
        "machine_count": sum(len(v["machines"]) for v in views),
        "boxes": views,
        "unassigned": unassigned,
    }


# -----------------------------------------------------------------------------
# FastAPI Lifecycle & Routes
# -----------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop = threading.Event()
    threading.Thread(target=_consume_events, args=(stop,), daemon=True, name="bff-event-consumer").start()
    yield
    stop.set()


app = FastAPI(title="uretOS Shopfloor BFF API", version="1.2.0", lifespan=lifespan)


def customer(request: Request) -> str:
    """Der angemeldete Kunde. Ihn setzt Traefik nach der Prüfung bei auth-api, nie die Anfrage selbst."""
    tenant_id = request.headers.get("X-Uretos-Tenant")
    if not tenant_id:
        raise HTTPException(status_code=401, detail="Bitte anmelden")
    return tenant_id


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/api/v1/shopfloor")
async def shopfloor_overview(tenant_id: str = Depends(customer)):
    try:
        boxes, machines = await asyncio.gather(
            asyncio.to_thread(query_rpc, "uretos.connectorbox.query.list", {}),
            asyncio.to_thread(query_rpc, "uretos.machine.query.list", {"tenant_id": tenant_id}, tenant_id),
        )
    except Exception:
        log.exception("Overview für '%s' fehlgeschlagen", tenant_id)
        raise HTTPException(status_code=502, detail="Boxen und Maschinen nicht abrufbar")
    if boxes is None or machines is None:
        raise HTTPException(status_code=504, detail="Keine Antwort auf die Abfrage der Boxen und Maschinen")
    if machines.get("error_code"):
        log.warning("Overview für '%s' fehlgeschlagen: %s", tenant_id, machines.get("error"))
        unknown = machines["error_code"] == "tenant_not_found"
        raise HTTPException(status_code=404 if unknown else 502, detail="Maschinen nicht abrufbar")
    return build_overview(tenant_id, boxes["connector_boxes"], machines["machines"], box_status_cache.snapshot(),
                          status_cache, telemetry_cache, event_feed)


def compute_field_distribution(history: list[dict], field: str) -> dict:
    """Berechnet eine Wertverteilung (Count pro einzigartigem Wert) aus einer
    Telemetrie-Historie für ein bestimmtes Feld. Liefert { wert: anzahl }."""
    distribution: dict[str, int] = {}
    for entry in history or []:
        value = entry.get(field)
        if value is None:
            continue
        key = str(value)
        distribution[key] = distribution.get(key, 0) + 1
    return distribution


@app.get("/api/v1/shopfloor/machines/{machine_id}/telemetry")
async def shopfloor_machine_telemetry(machine_id: str, limit: int = 50, tenant_id: str = Depends(customer)):
    """Liefert die Telemetrie-Historie einer Maschine aus der TimescaleDB."""
    try:
        result = await asyncio.to_thread(query_telemetry_rpc, tenant_id, machine_id, limit)
    except Exception as exc:
        log.warning("Telemetrie-Abfrage für '%s'/'%s' fehlgeschlagen: %s", tenant_id, machine_id, exc)
        raise HTTPException(status_code=502, detail=str(exc))
    history = result.get("history", []) if isinstance(result, dict) else []
    result["item_state_distribution"] = compute_field_distribution(history, "machinery_item_state")
    result["op_mode_distribution"] = compute_field_distribution(history, "machinery_operation_mode")
    return result


@app.get("/api/v1/shopfloor/machines/{machine_id}/status")
async def shopfloor_machine_status(
    machine_id: str, limit: int = 100, hours: int | None = Query(None, ge=1, le=168), tenant_id: str = Depends(customer)
):
    """
    Liefert die Status-Historie einer Maschine aus der TimescaleDB. Mit `hours` zusätzlich `periods`: lückenlose
    Zeiträume (from, to, status, error_code, machinery_item_state, machinery_operation_mode) bis jetzt;
    status 'no_data' = keine Telemetrie.
    """
    try:
        result = await asyncio.to_thread(query_status_rpc, tenant_id, machine_id, limit, hours)
    except Exception as exc:
        log.warning("Status-Abfrage für '%s'/'%s' fehlgeschlagen: %s", tenant_id, machine_id, exc)
        raise HTTPException(status_code=502, detail=str(exc))
    return result


def query_rpc(query_type: str, data: dict, tenant_id: str = "system", timeout: float = 10) -> dict | None:
    """Fragt einen Query-Service via Direct-Reply-To RPC ab. Liefert die Daten der Antwort, None = Timeout."""
    correlation_id = str(uuid.uuid4())
    connection = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    try:
        channel = connection.channel()
        channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
        replies = []

        def on_response(_ch, _method, properties, body):
            if properties.correlation_id == correlation_id:
                replies.append(json.loads(body))

        channel.basic_consume(queue="amq.rabbitmq.reply-to", on_message_callback=on_response, auto_ack=True)
        envelope = build_envelope(
            event_type=query_type,
            source="uretos/services/shopfloor-bff-api",
            data=data,
            tenant_id=tenant_id,
            messagetype="query",
            correlation_id=correlation_id,
        )
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=envelope["type"],
            properties=pika.BasicProperties(
                reply_to="amq.rabbitmq.reply-to",
                correlation_id=correlation_id,
                content_type="application/json",
            ),
            body=json.dumps(envelope).encode("utf-8"),
        )

        deadline = time.monotonic() + timeout
        while not replies and (remaining := deadline - time.monotonic()) > 0:
            connection.process_data_events(time_limit=remaining)
        return replies[0]["data"] if replies else None
    finally:
        connection.close()


@app.get("/api/v1/shopfloor/lov", dependencies=[Depends(customer)])
async def shopfloor_lov(lov_type: str, lang: str = "en"):
    """Liefert eine Werteliste (z. B. crew_role) in einer Sprache."""
    try:
        data = await asyncio.to_thread(query_rpc, "uretos.lov.query.list", {"lov_type": lov_type, "language_code": lang})
    except Exception:
        log.exception("LOV-Abfrage '%s' fehlgeschlagen", lov_type)
        raise HTTPException(status_code=502, detail="Werteliste nicht abrufbar")
    if data is None:
        raise HTTPException(status_code=504, detail="Keine Antwort vom lov-query-service")
    if data.get("error_code"):
        status = 400 if data["error_code"] == "invalid_query" else 500
        raise HTTPException(status_code=status, detail=data.get("error"))
    return data


@app.get("/api/v1/shopfloor/stream")
async def shopfloor_stream(request: Request, tenant_id: str = Depends(customer)):
    """
    Server-Sent Events (SSE) Stream für Live-Status und Telemetrie im 3D-Cockpit. Endet mit dem Token der Anmeldung:
    Der Browser verbindet sich dann neu und wird neu geprüft, sonst sähe ein Abgemeldeter weiter zu.
    """
    ends_at = time.monotonic() + float(request.headers.get("X-Uretos-Expires", 0)) - time.time()

    q = asyncio.Queue(maxsize=100)
    client = (tenant_id, q)
    with client_queues_lock:
        client_queues.append(client)

    async def event_generator():
        try:
            # Initialer Handshake für SSE-Verbindung
            yield {"event": "connected", "data": json.dumps({"status": "connected", "tenant_id": tenant_id})}
            while (remaining := ends_at - time.monotonic()) > 0:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=min(15.0, remaining))
                    yield {"event": "message", "data": msg}
                except asyncio.TimeoutError:
                    # Ping alle 15s als Keep-Alive
                    yield {"event": "ping", "data": json.dumps({"time": datetime.now(timezone.utc).isoformat()})}
        finally:
            with client_queues_lock:
                if client in client_queues:
                    client_queues.remove(client)

    return EventSourceResponse(event_generator())