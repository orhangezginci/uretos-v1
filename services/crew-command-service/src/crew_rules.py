"""
Validation rules of the crew-command-service (pure Python, no database access, unit-testable).
"""
from __future__ import annotations

from models import CREW_ZONES


class CrewRejected(Exception):
    """A rule was violated. `code` is machine readable, `reason` is safe for external clients."""

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


_FIELDS = {"name", "role_id", "clearance_level", "skills", "zone", "focus", "progress"}


def _invalid(reason: str) -> CrewRejected:
    return CrewRejected("invalid_crew_member", reason)


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 255:
        raise _invalid(f"'{field}' must be a non-empty text of at most 255 characters.")
    return value.strip()


def _number(value, field: str, low: int, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise _invalid(f"'{field}' must be a whole number from {low} to {high}.")
    return value


def validate_new_member(data: dict) -> dict:
    """Returns the cleaned fields of a new crew member or raises CrewRejected."""
    unknown = sorted(set(data) - _FIELDS)
    if unknown:
        raise _invalid(f"Unknown field(s): {', '.join(unknown)}")

    skills = data.get("skills", [])
    if not isinstance(skills, list):
        raise _invalid("'skills' must be a list.")

    zone = data.get("zone", "available")
    if zone not in CREW_ZONES:
        raise _invalid(f"'zone' must be one of: {', '.join(CREW_ZONES)}")

    focus = data.get("focus")
    return {
        "name": _text(data.get("name"), "name"),
        "role_id": _number(data.get("role_id"), "role_id", 1, 2147483647),
        "clearance_level": _number(data.get("clearance_level", 1), "clearance_level", 1, 4),
        "skills": [_text(s, "skills") for s in skills],
        "zone": zone,
        "focus": None if focus is None else _text(focus, "focus"),
        "progress": _number(data.get("progress", 0), "progress", 0, 100),
    }


def validate_update(data: dict) -> dict:
    """Returns the cleaned values of the sent fields only, or raises CrewRejected."""
    if not data:
        raise _invalid("Nothing to update.")
    # Fill the required fields with placeholders so the same rules apply as on create.
    checked = validate_new_member({"name": "placeholder", "role_id": 1, **data})
    return {field: checked[field] for field in data}
