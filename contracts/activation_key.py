"""
Format of the uretOS activation key: 20 characters in 4 groups, e.g. K7M4P-9XQ2R-H3VWT-6BNDJ.

19 random characters (95 bits) and a check character that catches typing mistakes. Without 0, 1,
I and O, which are easily confused. Only the hash is stored or sent over RabbitMQ, so the key is
readable exactly once: when it is created.

Reference: services copy this file instead of importing it, like cloudevent-v1.0.json.
"""
from __future__ import annotations

import hashlib
import secrets

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
LENGTH, GROUP = 20, 5


def _check_character(characters: str) -> str:
    """Luhn mod 32: finds every single wrong character and nearly all swapped neighbours."""
    total = 0
    for position, character in enumerate(reversed(characters)):
        value = ALPHABET.index(character) * (2 if position % 2 == 0 else 1)
        total += value // len(ALPHABET) + value % len(ALPHABET)
    return ALPHABET[-total % len(ALPHABET)]


def generate_key() -> str:
    characters = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH - 1))
    characters += _check_character(characters)
    return "-".join(characters[i:i + GROUP] for i in range(0, LENGTH, GROUP))


def normalize_key(entered: str) -> str | None:
    """The 20 characters without separators, or None if this cannot be a key (typing mistake)."""
    characters = "".join(entered.split()).replace("-", "").upper()
    if len(characters) != LENGTH or any(c not in ALPHABET for c in characters):
        return None
    return characters if _check_character(characters[:-1]) == characters[-1] else None


def hash_key(normalized: str) -> str:
    """SHA-256 is enough here: unlike a password, 95 random bits cannot be guessed."""
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()
