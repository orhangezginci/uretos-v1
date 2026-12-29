"""
The session JWT and the secrets behind the cookies.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import time
from pathlib import Path

import jwt

ISSUER = "uretos"
ALGORITHM = "HS256"  # only auth-api signs and checks tokens, nobody else needs a key
ACCESS_SECONDS = int(os.environ.get("AUTH_ACCESS_MINUTES", "15")) * 60
SECRET_FILE = Path(os.environ.get("AUTH_JWT_SECRET_FILE", "/data/jwt_secret"))


def _load_signing_key() -> str:
    """From the environment, otherwise created once and kept in the volume. There is no default value:
    whoever knows the key can log in as anybody."""
    configured = os.environ.get("AUTH_JWT_SECRET", "")
    if configured:
        if len(configured) < 32:
            raise SystemExit("AUTH_JWT_SECRET must have at least 32 characters.")
        return configured
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not SECRET_FILE.exists():
        temporary = SECRET_FILE.with_suffix(".new")
        temporary.touch(mode=0o600)
        temporary.write_text(secrets.token_urlsafe(48))
        temporary.replace(SECRET_FILE)
    return SECRET_FILE.read_text()


_signing_key = _load_signing_key()


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def create_token(tenant_id: str, user: dict, session_id: str) -> str:
    now = int(time.time())
    return jwt.encode({
        "iss": ISSUER, "iat": now, "exp": now + ACCESS_SECONDS, "sid": session_id,
        "sub": user["user_id"], "tenant": tenant_id, "role": user["role"], "name": user["name"],
        "must_change_password": user["must_change_password"],
    }, _signing_key, algorithm=ALGORITHM)


def read_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, _signing_key, algorithms=[ALGORITHM], issuer=ISSUER, options={
            "require": ["exp", "iat", "iss", "sub", "sid", "tenant", "role", "must_change_password"]})
    except jwt.PyJWTError:
        return None
