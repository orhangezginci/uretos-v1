"""
Customers and connector boxes, used by the REST interface and by operator_cli.py.
"""
from __future__ import annotations

import time

from bus import Unavailable, command, query

PROVISIONING_TIMEOUT_SECONDS = 100  # a new customer gets an own database container
REGISTRY_TIMEOUT_SECONDS = 10


def list_tenants() -> list:
    """Without the addresses of the databases, nobody outside needs them."""
    tenants = query("uretos.tenant.query.list", "system", {})["tenants"]
    return [{field: tenant[field] for field in ("tenant_id", "status", "created_at")} for tenant in tenants]


def create_tenant(tenant_id: str) -> dict:
    created = command("uretos.tenant.command.create", "system", {"tenant_id": tenant_id},
                      "uretos.tenant.event.provisioned", "uretos.tenant.event.provisioning_failed",
                      failure_code="tenant_not_created", timeout=PROVISIONING_TIMEOUT_SECONDS)
    # tenant-command-service enters the customer after the same event. Before that nothing can be done with it.
    deadline = time.monotonic() + REGISTRY_TIMEOUT_SECONDS
    while created["tenant_id"] not in [tenant["tenant_id"] for tenant in list_tenants()]:
        if time.monotonic() > deadline:
            raise Unavailable
        time.sleep(0.3)
    return {"tenant_id": created["tenant_id"]}  # the event also carries the passwords of the new databases


def list_boxes() -> list:
    return query("uretos.connectorbox.query.list", "system", {})["connector_boxes"]


def create_box(tenant_id: str, hardware_id: str, mac_address: str) -> dict:
    created = command("uretos.connectorbox.command.create", "system",
                      {"tenant_id": tenant_id, "hardware_id": hardware_id, "mac_address": mac_address},
                      "uretos.connectorbox.event.created", "uretos.connectorbox.event.creation_failed",
                      failure_code="box_not_created")
    return {field: created[field] for field in ("box_id", "tenant_id", "hardware_id", "status")}


def allow_pairing(box_id: str, mac_address: str) -> dict:
    """For a replaced or reset box. The old key ends, the machines and their history stay."""
    return command("uretos.connectorbox.command.reset_pairing", "system", {"box_id": box_id, "mac_address": mac_address},
                   "uretos.connectorbox.event.pairing_reset", "uretos.connectorbox.event.reset_pairing_failed")


def update_box(box_id: str, changes: dict) -> dict:
    return command("uretos.connectorbox.command.update", "system", {**changes, "box_id": box_id},
                   "uretos.connectorbox.event.updated", "uretos.connectorbox.event.update_failed",
                   failure_code="invalid_request")
