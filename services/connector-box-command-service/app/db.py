"""
System-Postgres access for the connector-box registry - WRITE SIDE ONLY.

This service is the single writer for the `connector_boxes` table. Each box
is mandatorily linked to a tenant at creation time (no "unassigned" boxes -
boxes are only built after a customer order comes in).

A box makes its own key at its first start. Here is only the hash of it. The first key is accepted if the box
also knows the hardware_id and has the MAC address the super_admin entered. There is no time limit: a box may
lie on a shelf for months and still has to work by plugging it in. After that no other key is accepted until a
super_admin allows it with reset_pairing().
"""
from __future__ import annotations

import os
import re
import uuid
from typing import Any

import psycopg
from psycopg.rows import dict_row

SYSTEM_DB_URL = os.environ.get(
    "SYSTEM_DB_URL",
    "postgresql://uretos_system:uretos_system_dev_pass@system-postgres:5432/uretos_system",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS connector_boxes (
    box_id          UUID PRIMARY KEY,
    tenant_id       TEXT NOT NULL REFERENCES tenants(tenant_id),
    hardware_id     TEXT NOT NULL UNIQUE,
    mac_address     TEXT NOT NULL UNIQUE,
    status          TEXT NOT NULL DEFAULT 'pending_pairing',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE connector_boxes ADD COLUMN IF NOT EXISTS key_hash TEXT UNIQUE;
ALTER TABLE connector_boxes ADD COLUMN IF NOT EXISTS paired_at TIMESTAMPTZ;
ALTER TABLE connector_boxes ADD COLUMN IF NOT EXISTS blocked BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE connector_boxes DROP COLUMN IF EXISTS pairing_token;
"""
_PUBLIC = "box_id::text, tenant_id, hardware_id, mac_address, status, blocked"


class ConnectorBoxError(RuntimeError):
    def __init__(self, reason: str, code: str | None = None):
        super().__init__(reason)
        self.code = code


def ensure_schema() -> None:
    with psycopg.connect(SYSTEM_DB_URL) as conn:
        conn.execute(_SCHEMA)


def normalize_mac(value: Any) -> str | None:
    """'aa-bb-cc-dd-ee-ff', 'AABB.CCDD.EEFF' and so on -> 'AA:BB:CC:DD:EE:FF', None if it is no MAC address."""
    digits = re.sub(r"[\s:.\-]", "", value).upper() if isinstance(value, str) else ""
    return ":".join(re.findall("..", digits)) if re.fullmatch(r"[0-9A-F]{12}", digits) else None


def _required_mac(value: Any) -> str:
    mac = normalize_mac(value)
    if mac is None:
        raise ConnectorBoxError("The MAC address needs 12 digits, for example AA:BB:CC:DD:EE:FF.", "invalid_mac")
    return mac


def insert_connector_box(tenant_id: str, hardware_id: str, mac_address: str) -> dict[str, Any]:
    mac_address = _required_mac(mac_address)
    try:
        with psycopg.connect(SYSTEM_DB_URL, row_factory=dict_row) as conn:
            return conn.execute(
                f"""
                INSERT INTO connector_boxes (box_id, tenant_id, hardware_id, mac_address)
                VALUES (%s, %s, %s, %s) RETURNING {_PUBLIC}
                """,
                (str(uuid.uuid4()), tenant_id, hardware_id, mac_address),
            ).fetchone()
    except psycopg.errors.ForeignKeyViolation as exc:
        raise ConnectorBoxError(f"Tenant '{tenant_id}' does not exist") from exc
    except psycopg.errors.UniqueViolation as exc:
        raise ConnectorBoxError(
            f"hardware_id '{hardware_id}' or mac_address '{mac_address}' "
            "already registered to another box"
        ) from exc


def pair_connector_box(hardware_id: str, key_hash: str | None = None, mac_addresses: list | None = None) -> dict[str, Any]:
    """
    pending_pairing -> paired. The same key again is accepted, so a box that never received the answer just repeats
    it. Without key_hash: box software from before the key, allowed until the gateway requires the key.
    """
    with psycopg.connect(SYSTEM_DB_URL, row_factory=dict_row) as conn:
        box = conn.execute(
            "SELECT status, blocked, key_hash, mac_address FROM connector_boxes WHERE hardware_id = %s FOR UPDATE",
            (hardware_id,),
        ).fetchone()
        if box is None:
            raise ConnectorBoxError(f"Unknown hardware_id '{hardware_id}'", "box_not_found")
        if box["blocked"]:
            raise ConnectorBoxError(f"Box '{hardware_id}' is blocked", "box_blocked")

        if key_hash is None:
            if box["status"] != "pending_pairing" or box["key_hash"]:
                raise ConnectorBoxError(f"Box '{hardware_id}' is not in pending_pairing state "
                                        f"(current status: '{box['status']}')", "already_paired")
        else:
            if not isinstance(key_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", key_hash):
                raise ConnectorBoxError("key_hash must be a SHA-256 hash", "invalid_key")
            if box["key_hash"] not in (None, key_hash):
                raise ConnectorBoxError(f"Box '{hardware_id}' already has another key", "already_paired")
            macs = {normalize_mac(mac) for mac in mac_addresses} if isinstance(mac_addresses, list) else set()
            if box["key_hash"] is None and normalize_mac(box["mac_address"]) not in macs - {None}:
                raise ConnectorBoxError(f"Box '{hardware_id}' has another MAC address than registered", "wrong_mac")
            # Asked before, because PostgreSQL writes the hash into its log when the UNIQUE constraint refuses it.
            if conn.execute("SELECT 1 FROM connector_boxes WHERE key_hash = %s AND hardware_id <> %s",
                            (key_hash, hardware_id)).fetchone():
                raise ConnectorBoxError("Another box already uses this key", "invalid_key")

        return conn.execute(
            f"""
            UPDATE connector_boxes
            SET status = 'paired', key_hash = COALESCE(%s, key_hash), paired_at = COALESCE(paired_at, now())
            WHERE hardware_id = %s RETURNING {_PUBLIC}
            """,
            (key_hash, hardware_id),
        ).fetchone()


def _change(box_id: str, assignments: str, values: tuple) -> dict[str, Any]:
    try:
        with psycopg.connect(SYSTEM_DB_URL, row_factory=dict_row) as conn:
            box = conn.execute(f"UPDATE connector_boxes SET {assignments} WHERE box_id::text = %s RETURNING {_PUBLIC}",
                               (*values, box_id)).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise ConnectorBoxError("Another box already has this MAC address.", "mac_taken") from exc
    if box is None:
        raise ConnectorBoxError("Connector box not found.", "box_not_found")
    return box


def reset_pairing(box_id: str, mac_address: str) -> dict[str, Any]:
    """For a replaced or reset box: the old key ends, the next first key is accepted. Machines stay, they hang on box_id."""
    return _change(box_id, "status = 'pending_pairing', key_hash = NULL, paired_at = NULL, mac_address = %s",
                   (_required_mac(mac_address),))


def set_blocked(box_id: str, blocked: bool) -> dict[str, Any]:
    if not isinstance(blocked, bool):
        raise ConnectorBoxError("'blocked' must be true or false.", "invalid_request")
    return _change(box_id, "blocked = %s", (blocked,))
