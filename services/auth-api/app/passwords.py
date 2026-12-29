"""
Password rules and hashing. The password itself never leaves auth-api.
"""
from __future__ import annotations

import threading

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_LENGTH, MAX_LENGTH = 10, 128

_hasher = PasswordHasher()  # argon2id
_slots = threading.BoundedSemaphore(4)  # each check needs 64 MB of memory
_DUMMY_HASH = _hasher.hash("nobody has this password")


def problem_with(password, email: str) -> str | None:
    """Why this cannot be a new password, or None."""
    if not isinstance(password, str) or not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        return f"The password must have {MIN_LENGTH} to {MAX_LENGTH} characters."
    if len(set(password)) < 5:
        return "The password must contain at least 5 different characters."
    if password.strip().lower() == email.strip().lower():
        return "The password must not be the e-mail address."
    return None


def hash_password(password: str) -> str:
    with _slots:
        return _hasher.hash(password)


def matches(password, stored_hash: str | None) -> bool:
    """Takes equally long for an unknown user, so that nobody can find out which e-mails exist."""
    usable = isinstance(password, str) and len(password) <= MAX_LENGTH
    try:
        with _slots:
            _hasher.verify(stored_hash or _DUMMY_HASH, password if usable else "")
        return usable and stored_hash is not None
    except (VerificationError, InvalidHashError):
        return False
