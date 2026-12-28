"""
Registration rules of the machine-command-service (pure Python, no database access, unit-testable).

  1. A machine belongs to at most ONE connector box          -> error_code "machine_taken"
  2. A box holds at most `limit` machines (license)          -> error_code "box_limit_reached"

Which machine is meant is decided by resolve_identities(): by manufacturer + serial number, so a renamed machine keeps
its machine_id and with it everything stored under that ID (crew, required level, history).

db.py loads the facts (who owns what) inside one transaction that holds a per-tenant lock and asks
check_registration() whether the requested registration is allowed. Nothing is written if it is not.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass


class RegistrationRejected(Exception):
    """A rule was violated. `code` is machine readable (travels to the gateway), `reason` is safe for external clients
    (it names machine ids, but never other boxes, hosts or credentials)."""

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class KnownMachine:
    """A machine that is already registered in the tenant."""

    machine_id: str
    name: str | None
    identity_key: str | None


def identity_key(machine: dict) -> str | None:
    """Manufacturer + serial number, None without a serial number. A serial number alone is only unique per manufacturer."""
    serial = str(machine.get("serial") or machine.get("serial_number") or "").strip()
    manufacturer = str(machine.get("manufacturer") or "").strip()
    return f"{manufacturer}|{serial}".lower() if serial else None


def new_machine_id() -> str:
    return f"M-{uuid.uuid4().hex[:12].upper()}"


def resolve_identities(machines: list[dict], known: list[KnownMachine]) -> list[tuple[str, dict]]:
    """
    -> [(machine_id, machine)] in the given order. The machine_id is a fixed internal ID, a name is only a label:

      - An own ID of the caller (machine_id/node_id that is not just the name) is used as it is.
      - Same manufacturer + serial number  -> same machine, also under a new name.
      - Serial number unknown on one side  -> same machine if the name matches.
      - Otherwise                          -> new machine with a generated ID.

    Machines that share a serial number (`serial_unique` is False, or several are registered with it) are never merged:
    for them the name decides.
    """
    for m in machines:
        if not (m.get("machine_id") or m.get("node_id") or m.get("name")):
            raise RegistrationRejected("invalid_machine", "Machine entry without machine_id, node_id or name.")

    resolved: dict[int, str] = {}

    def candidates(condition) -> list[KnownMachine]:
        return [k for k in known if k.machine_id not in resolved.values() and condition(k)]

    # Whoever brings a certain identity goes first, so that a mere name cannot take the machine away
    by_certainty = sorted(range(len(machines)), key=lambda i: (_own_id(machines[i]) is None, identity_key(machines[i]) is None))
    for i in by_certainty:
        m, own_id, key = machines[i], _own_id(machines[i]), identity_key(machines[i])
        if own_id:
            resolved[i] = own_id
            continue
        found = []
        if key:
            same_serial = candidates(lambda k: k.identity_key == key)
            found = [k for k in same_serial if k.name == m.get("name")]
            if not found and len(same_serial) == 1 and m.get("serial_unique", True):
                found = same_serial  # renamed
        if not found:
            found = candidates(lambda k: k.name == m.get("name") and (key is None or k.identity_key is None))
        if len(found) > 1:
            raise RegistrationRejected(
                "machine_ambiguous", f"Several machines are named '{m.get('name')}', a unique serial number is needed.")
        resolved[i] = found[0].machine_id if found else new_machine_id()

    return [(resolved[i], m) for i, m in enumerate(machines)]


def _own_id(machine: dict) -> str | None:
    own_id = machine.get("machine_id") or machine.get("node_id")
    return str(own_id) if own_id and own_id != machine.get("name") else None


def check_registration(ids: list[str], taken_elsewhere: set[str], owned_by_box: set[str], limit: int) -> list[str]:
    """Raises RegistrationRejected or returns the ids that are NEW for this box.
    Re-registering a machine the box already owns is an update and does not count against the limit."""
    if len(set(ids)) != len(ids):
        raise RegistrationRejected("duplicate_in_batch", "The same machine appears more than once in one registration.")
    taken = taken_elsewhere & set(ids)
    if taken:
        raise RegistrationRejected(
            "machine_taken", "Machine(s) already assigned to another connector box: " + ", ".join(sorted(taken)))
    new = [i for i in ids if i not in owned_by_box]
    if len(owned_by_box) + len(new) > limit:
        raise RegistrationRejected(
            "box_limit_reached",
            f"Box limit reached: {len(owned_by_box)} of {limit} machines already assigned, {len(new)} new requested.")
    return new
