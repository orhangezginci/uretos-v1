"""
System-Postgres access for the connector-box registry - READ SIDE ONLY.

This service never writes to the `connector_boxes` table -
connector-box-command-service is the single writer, per uretOS's CQRS
convention.

The hash of the key never leaves this file. Who asks by key gets the box, or nothing.
"""
from __future__ import annotations

import os
from typing import Any

import psycopg
from psycopg.rows import dict_row

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)
_SELECT = """
    SELECT box_id::text, tenant_id, hardware_id, mac_address, status, blocked, key_hash IS NOT NULL AS has_key,
           created_at, paired_at
    FROM connector_boxes
"""


def _select(rest: str, values: tuple = ()) -> list[dict[str, Any]]:
    with psycopg.connect(SYSTEM_DB_URL, row_factory=dict_row) as conn:
        rows = conn.execute(_SELECT + rest, values).fetchall()
    for row in rows:
        for field in ("created_at", "paired_at"):
            row[field] = row[field] and row[field].isoformat()
    return rows


def get_connector_box_by_hardware_id(hardware_id: Any) -> dict[str, Any] | None:
    return next(iter(_select("WHERE hardware_id = %s", (str(hardware_id),))), None)


def get_connector_box_by_key(key_hash: Any) -> dict[str, Any] | None:
    return next(iter(_select("WHERE key_hash = %s", (str(key_hash),))), None)


def list_connector_boxes() -> list[dict[str, Any]]:
    return _select("ORDER BY created_at DESC")
