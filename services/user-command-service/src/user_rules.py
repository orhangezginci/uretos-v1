"""
Validation rules of the user-command-service (pure Python, no database access, unit-testable).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from models import USER_STATUSES


class UserRejected(Exception):
    """A rule was violated. `code` is machine readable, `reason` is safe for external clients."""

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")
_ARGON2ID = re.compile(r"\$argon2id\$v=19\$m=(\d{1,8}),t=(\d{1,4}),p=(\d{1,3})\$[A-Za-z0-9+/]{16,}\$[A-Za-z0-9+/]{32,}")
MIN_MEMORY_KIB = 19456  # OWASP minimum for argon2id together with two rounds
MIN_ROUNDS = 2
_SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_SESSION = timedelta(days=31)


def _invalid(reason: str) -> UserRejected:
    return UserRejected("invalid_user", reason)


def _name(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 255:
        raise _invalid("'name' must be a non-empty text of at most 255 characters.")
    return value.strip()


def _email(value) -> str:
    email = value.strip().lower() if isinstance(value, str) else ""
    if len(email) > 254 or not _EMAIL.fullmatch(email):
        raise _invalid("'email' must be a valid e-mail address.")
    return email


def _one_of(value, field: str, allowed: tuple) -> str:
    if value not in allowed:
        raise _invalid(f"'{field}' must be one of: {', '.join(allowed)}")
    return value


def _password_hash(value) -> str:
    # Never repeat the value: somebody may have sent the password itself by mistake.
    match = _ARGON2ID.fullmatch(value) if isinstance(value, str) and len(value) <= 255 else None
    if not match or int(match[1]) < MIN_MEMORY_KIB or int(match[2]) < MIN_ROUNDS:
        raise _invalid("'password_hash' must be an argon2id hash of sufficient strength.")
    return value


def _flag(value, field: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"'{field}' must be true or false.")
    return value


def _only(data: dict, allowed: set) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _invalid(f"Unknown field(s): {', '.join(unknown)}")


def validate_new_user(data: dict, roles: tuple) -> dict:
    """Returns the cleaned fields of a new user or raises UserRejected."""
    _only(data, {"email", "name", "role", "password_hash"})
    return {
        "email": _email(data.get("email")),
        "name": _name(data.get("name")),
        "role": _one_of(data.get("role"), "role", roles),
        "password_hash": _password_hash(data.get("password_hash")),
        "must_change_password": True,  # whoever creates the user knows this first password
    }


def validate_first_admin(data: dict) -> dict:
    """Like a new user, but the person chose this password for themselves."""
    _only(data, {"email", "name", "password_hash"})
    return {
        "email": _email(data.get("email")),
        "name": _name(data.get("name")),
        "password_hash": _password_hash(data.get("password_hash")),
        "must_change_password": False,
    }


def validate_update(data: dict, roles: tuple) -> dict:
    """Returns the cleaned values of the sent fields only, or raises UserRejected."""
    if not data:
        raise _invalid("Nothing to update.")
    _only(data, {"email", "name", "role", "status"})
    checks = {
        "email": _email,
        "name": _name,
        "role": lambda value: _one_of(value, "role", roles),
        "status": lambda value: _one_of(value, "status", USER_STATUSES),
    }
    return {field: checks[field](value) for field, value in data.items()}


def validate_password(data: dict) -> dict:
    """must_change_password: true when somebody else resets the password, false when the user chose it.
    keep_session_id: the login that stays, all others of the user end."""
    _only(data, {"password_hash", "must_change_password", "keep_session_id"})
    return {
        "password_hash": _password_hash(data.get("password_hash")),
        "must_change_password": _flag(data.get("must_change_password"), "must_change_password"),
    }


def validate_secret_hash(value) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise _invalid("'secret_hash' must be a SHA-256 hash.")
    return value


def validate_session(data: dict) -> dict:
    _only(data, {"secret_hash", "workplace_id", "expires_at"})
    workplace_id = data.get("workplace_id")
    if workplace_id is not None and (not isinstance(workplace_id, str) or not 1 <= len(workplace_id) <= 36):
        raise _invalid("'workplace_id' must be a text of at most 36 characters.")
    now = datetime.now(timezone.utc)
    try:
        expires_at = datetime.fromisoformat(data.get("expires_at"))
        if not now < expires_at <= now + MAX_SESSION:
            raise ValueError
    except (TypeError, ValueError):  # TypeError: no text, or a time without time zone
        raise _invalid(f"'expires_at' must be a time within the next {MAX_SESSION.days} days, with time zone.") from None
    return {"secret_hash": validate_secret_hash(data.get("secret_hash")), "workplace_id": workplace_id, "expires_at": expires_at}
