"""
Validation rules of the licence-command-service (pure Python, no database access, unit-testable).
"""
from __future__ import annotations

import ipaddress
import re

from models import LICENCE_STATUSES


class LicenceRejected(Exception):
    """A rule was violated. `code` is machine readable, `reason` is safe for external clients."""

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


_SHA256 = re.compile(r"[0-9a-f]{64}")


def _invalid(reason: str) -> LicenceRejected:
    return LicenceRejected("invalid_licence", reason)


def _hash(value, field: str) -> str:
    # Never repeat the value: somebody may have sent the key itself by mistake.
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise _invalid(f"'{field}' must be a SHA-256 hash.")
    return value


def _max_workplaces(value) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 10000:
        raise _invalid("'max_workplaces' must be a whole number from 1 to 10000.")
    return value


def _status(value) -> str:
    if value not in LICENCE_STATUSES:
        raise _invalid(f"'status' must be one of: {', '.join(LICENCE_STATUSES)}")
    return value


def _name(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 255:
        raise _invalid("'name' must be a non-empty text of at most 255 characters.")
    return value.strip()


def _ip_address(value) -> str | None:
    if value is None:
        return None
    try:
        if not isinstance(value, str) or "%" in value:  # numbers and zone ids are accepted by ipaddress
            raise ValueError
        return str(ipaddress.ip_address(value))
    except ValueError:
        raise _invalid("'ip_address' is not a valid IP address.") from None


def _user_agent(value) -> str | None:
    if value is not None and not isinstance(value, str):
        raise _invalid("'user_agent' must be a text.")
    return value.replace("\x00", "")[:255] if value else None


_CHECKS = {
    "key_hash": lambda value: _hash(value, "key_hash"),
    "secret_hash": lambda value: _hash(value, "secret_hash"),
    "max_workplaces": _max_workplaces,
    "status": _status,
    "name": _name,
    "ip_address": _ip_address,
    "user_agent": _user_agent,
}


def check_fields(data: dict, required: tuple, optional: tuple = ()) -> dict:
    """Returns the cleaned values, or raises LicenceRejected for missing, unknown or wrong ones."""
    unknown = sorted(set(data) - set(required) - set(optional))
    if unknown:
        raise _invalid(f"Unknown field(s): {', '.join(unknown)}")
    fields = {field: _CHECKS[field](data.get(field)) for field in required}
    return {**fields, **{field: _CHECKS[field](data[field]) for field in optional if field in data}}
