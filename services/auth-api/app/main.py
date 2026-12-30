"""
auth-api

The entrance to uretOS: activates a PC, logs users in and out. No database access, everything goes
over RabbitMQ to the user and licence services.

Three cookies, none of them readable for JavaScript:
  uretos_workplace   secret of the activated PC, tells the customer
  uretos_session     secret of the login, ends after AUTH_SESSION_HOURS or when the user is blocked
  uretos_token       the session JWT (user, customer, role), valid for AUTH_ACCESS_MINUTES and renewed
                     with the two others. Until then a blocked user keeps a token that still works.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, request
from werkzeug.middleware.proxy_fix import ProxyFix

import guard
import passwords
import tokens
from activation_key import hash_key, normalize_key
from bus import Rejected, Unavailable, command, query

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("pika").setLevel(logging.WARNING)
log = logging.getLogger("auth-api")

BASE = "/api/v1/auth"
SYSTEM_TENANT = "system"  # reserved in contracts/cloudevent-v1.0.json
SESSION_HOURS = int(os.environ.get("AUTH_SESSION_HOURS", "12"))
WORKPLACE_DAYS = 400  # the longest time browsers allow, extended with every visit
COOKIE_SECURE = os.environ.get("AUTH_COOKIE_SECURE", "true").lower() != "false"
ALLOWED_ORIGINS = {o.strip() for o in os.environ.get("AUTH_ALLOWED_ORIGINS", "").split(",") if o.strip()}

WORKPLACE_COOKIE, SESSION_COOKIE, TOKEN_COOKIE = "uretos_workplace", "uretos_session", "uretos_token"
COOKIE_PATHS = {WORKPLACE_COOKIE: BASE, SESSION_COOKIE: BASE, TOKEN_COOKIE: "/api/v1"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)  # exactly one proxy in front: Traefik


class Refused(Exception):
    def __init__(self, status: int, code: str, reason: str, log_out: bool = False):
        super().__init__(reason)
        self.status, self.code, self.reason, self.log_out = status, code, reason, log_out


# --- answers and cookies ----------------------------------------------------------------------------

def _set_cookie(response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(name, value, max_age=max_age, path=COOKIE_PATHS[name],
                        httponly=True, secure=COOKIE_SECURE, samesite="Strict")


def _log_out(response) -> None:
    for name in (SESSION_COOKIE, TOKEN_COOKIE):
        _set_cookie(response, name, "", 0)


def _error(status: int, code: str, reason: str):
    response = jsonify({"error": reason, "error_code": code})
    response.status_code = status
    return response


@app.before_request
def _check_origin():
    """Other websites must not act with the cookies of a logged-in user."""
    origin = request.headers.get("Origin")
    if origin and origin not in ALLOWED_ORIGINS and request.method not in ("GET", "HEAD", "OPTIONS"):
        return _error(403, "origin_not_allowed", "This website may not use the login.")
    return None


@app.after_request
def _add_headers(response):
    origin = request.headers.get("Origin")
    if origin in ALLOWED_ORIGINS:  # cookies need the exact address, '*' is not possible
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, Accept"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Vary"] = "Origin"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(Refused)
def _on_refused(e: Refused):
    response = _error(e.status, e.code, e.reason)
    if e.log_out:
        _log_out(response)
    return response


@app.errorhandler(guard.TooManyAttempts)
def _on_too_many(e: guard.TooManyAttempts):
    log.warning("Too many attempts on %s", request.path)
    response = _error(429, "too_many_attempts", "Too many attempts. Please try again later.")
    response.headers["Retry-After"] = str(e.retry_after)
    return response


@app.errorhandler(Unavailable)
def _on_unavailable(_e):
    return _error(503, "unavailable", "The login is not available at the moment.")


@app.errorhandler(Rejected)
def _on_rejected(e: Rejected):
    return _error(409, e.code, e.reason)


def _body(*fields: str) -> list:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise Refused(400, "invalid_request", "A JSON object is required.")
    for field in fields:
        if not isinstance(data.get(field), str) or not data[field].strip() or len(data[field]) > 255:
            raise Refused(400, "invalid_request", f"'{field}' is required.")
    return [data[field] for field in fields]


# --- who is asking ----------------------------------------------------------------------------------

def _find_workplace() -> dict | None:
    secret = request.cookies.get(WORKPLACE_COOKIE)
    if not secret:
        return None
    return query("uretos.licence.query.workplace", SYSTEM_TENANT, {"secret_hash": tokens.hash_secret(secret)})["workplace"]


def _require_workplace() -> dict:
    workplace = _find_workplace()
    if workplace is None:
        raise Refused(403, "workplace_not_activated", "uretOS is not activated on this PC.", log_out=True)
    if workplace["licence_status"] != "active":
        raise Refused(403, "licence_blocked", "The licence is blocked.", log_out=True)
    return workplace


def _require_session() -> tuple[str, dict]:
    """-> (tenant_id, running session with its user). The tenant in the cookie is only a hint where to
    look: the secret must exist there, and the PC must belong to the same customer."""
    not_logged_in = Refused(401, "not_logged_in", "Please log in.", log_out=True)
    tenant_id, _, secret = request.cookies.get(SESSION_COOKIE, "").partition(".")
    if not tenant_id or not secret:
        raise not_logged_in
    workplace_id = None
    if tenant_id != SYSTEM_TENANT:
        workplace = _require_workplace()
        if workplace["tenant_id"] != tenant_id:
            raise not_logged_in
        workplace_id = workplace["workplace_id"]
    session = query("uretos.user.query.session", tenant_id,
                    {"tenant_id": tenant_id, "secret_hash": tokens.hash_secret(secret)})["session"]
    if session is None or session["workplace_id"] != workplace_id:
        raise not_logged_in
    return tenant_id, session


def _user_view(tenant_id: str, user: dict) -> dict:
    return {"tenant_id": tenant_id, "user_id": user["user_id"], "name": user["name"], "role": user["role"],
            "must_change_password": user["must_change_password"]}


def _with_token(tenant_id: str, user: dict, session_id: str):
    response = jsonify({"user": _user_view(tenant_id, user)})
    _set_cookie(response, TOKEN_COOKIE, tokens.create_token(tenant_id, user, session_id), tokens.ACCESS_SECONDS)
    return response


def _start_session(tenant_id: str, user: dict, workplace_id: str | None):
    secret = tokens.new_secret()
    expires_at = datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS)
    session = command("uretos.user.command.start_session", tenant_id, {
        "user_id": user["user_id"], "secret_hash": tokens.hash_secret(secret),
        "workplace_id": workplace_id, "expires_at": expires_at.isoformat(),
    }, "uretos.user.event.session_started", "uretos.user.event.start_session_failed")["session"]
    response = _with_token(tenant_id, user, session["session_id"])
    _set_cookie(response, SESSION_COOKIE, f"{tenant_id}.{secret}", SESSION_HOURS * 3600)
    return response


def _check_password(tenant_id: str, email: str, password: str) -> dict:
    """-> the user, or raises. The same answer for a wrong password and an unknown e-mail."""
    account = (tenant_id, email.strip().lower())
    limits = {
        ("login", *account, request.remote_addr): 5,
        ("login", *account): 20,
        ("login", request.remote_addr): 50,
    }
    guard.attempt(limits)
    try:
        user = query("uretos.user.query.credentials", tenant_id, {"tenant_id": tenant_id, "email": email})["user"]
    except Unavailable:
        guard.succeeded(limits)  # our problem, not a guess
        raise
    if not passwords.matches(password, user and user["password_hash"]):
        log.info("Login refused for '%s'", tenant_id)
        raise Refused(401, "wrong_credentials", "E-mail or password is wrong.")
    guard.succeeded(limits)
    if user["status"] != "active":
        raise Refused(403, "user_blocked", "This user is blocked.")
    return user


# --- routes -----------------------------------------------------------------------------------------

@app.route(f"{BASE}/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok", "service": "auth-api"})


@app.route(f"{BASE}/workplace", methods=["GET"])
def workplace_status():
    """What the shell shows first: activation, first admin or login."""
    workplace = _find_workplace()
    if workplace is None:
        return jsonify({"activated": False})
    tenant_id = workplace["tenant_id"]
    users = query("uretos.user.query.list", tenant_id, {"tenant_id": tenant_id})["users"]
    response = jsonify({
        "activated": True, "tenant_id": tenant_id, "name": workplace["name"],
        "licence_status": workplace["licence_status"], "needs_first_admin": not users,
    })
    _set_cookie(response, WORKPLACE_COOKIE, request.cookies[WORKPLACE_COOKIE], WORKPLACE_DAYS * 86400)
    return response


@app.route(f"{BASE}/activate", methods=["POST"])
def activate():
    entered, name = _body("key", "name")
    if _find_workplace() is not None:
        raise Refused(409, "already_activated", "uretOS is already activated on this PC.")
    key = normalize_key(entered)
    if key is None:  # costs no attempt: the check character says it cannot be a key
        raise Refused(400, "mistyped_key", "Please check the activation key, it contains a typing mistake.")
    limits = {("activate", request.remote_addr): 10}
    guard.attempt(limits)
    secret = tokens.new_secret()
    try:
        workplace = command("uretos.licence.command.activate", SYSTEM_TENANT, {
            "key_hash": hash_key(key), "secret_hash": tokens.hash_secret(secret), "name": name,
            "ip_address": request.remote_addr, "user_agent": request.headers.get("User-Agent"),
        }, "uretos.licence.event.activated", "uretos.licence.event.activate_failed")
    except Rejected as e:
        if e.code != "unknown_key":
            guard.succeeded(limits)
        raise Refused(400 if e.code == "invalid_licence" else 403, e.code, e.reason) from None
    except Unavailable:
        guard.succeeded(limits)
        raise
    guard.succeeded(limits)
    log.info("Workplace %s activated for '%s'", workplace["workplace_id"], workplace["tenant_id"])
    response = jsonify({field: workplace[field] for field in ("tenant_id", "name", "used_workplaces", "max_workplaces")})
    _set_cookie(response, WORKPLACE_COOKIE, secret, WORKPLACE_DAYS * 86400)
    return response, 201


@app.route(f"{BASE}/first-admin", methods=["POST"])
def first_admin():
    """On the first activated PC of a customer, only while the customer has no user."""
    workplace = _require_workplace()
    email, name, password = _body("email", "name", "password")
    problem = passwords.problem_with(password, email)
    if problem:
        raise Refused(400, "weak_password", problem)
    tenant_id = workplace["tenant_id"]
    guard.attempt({("first-admin", request.remote_addr): 20})
    user = command("uretos.user.command.create_first_admin", tenant_id, {
        "email": email, "name": name, "password_hash": passwords.hash_password(password),
    }, "uretos.user.event.first_admin_created", "uretos.user.event.create_first_admin_failed")["user"]
    log.info("First admin %s of '%s' created", user["user_id"], tenant_id)
    return _start_session(tenant_id, user, workplace["workplace_id"]), 201


@app.route(f"{BASE}/login", methods=["POST"])
def login():
    workplace = _require_workplace()
    email, password = _body("email", "password")
    user = _check_password(workplace["tenant_id"], email, password)
    return _start_session(workplace["tenant_id"], user, workplace["workplace_id"])


@app.route(f"{BASE}/system/login", methods=["POST"])
def system_login():
    """For super_admins: they belong to no customer and need no activated PC."""
    email, password = _body("email", "password")
    user = _check_password(SYSTEM_TENANT, email, password)
    return _start_session(SYSTEM_TENANT, user, None)


@app.route(f"{BASE}/refresh", methods=["POST"])
def refresh():
    """A new JWT with the user as they are now: role changes and blocking arrive here."""
    tenant_id, session = _require_session()
    return _with_token(tenant_id, session["user"], session["session_id"])


@app.route(f"{BASE}/me", methods=["GET"])
def me():
    claims = tokens.read_token(request.cookies.get(TOKEN_COOKIE, ""))
    if claims is None:
        raise Refused(401, "token_expired", "Please renew the session.")
    return jsonify({"user": _user_view(claims["tenant"], {**claims, "user_id": claims["sub"]})})


@app.route(f"{BASE}/check", methods=["GET"])
def check():
    """Traefik asks this before it lets a request through to another service (forwardAuth), and hands the
    X-Uretos-* headers on. Without RabbitMQ, because it runs for every single request.
    ?role=... lets only this role in, ?only=customers everybody who belongs to a customer.
    A window that still shows another customer says so in X-Expected-Tenant and is refused."""
    origin = request.headers.get("Origin")
    if origin and origin not in ALLOWED_ORIGINS and request.headers.get("X-Forwarded-Method") not in ("GET", "HEAD"):
        raise Refused(403, "origin_not_allowed", "This website may not use the login.")
    claims = tokens.read_token(request.cookies.get(TOKEN_COOKIE, ""))
    if claims is None:
        raise Refused(401, "token_expired", "Please log in or renew the session.")
    if claims["must_change_password"]:
        raise Refused(403, "password_change_required", "Please choose your own password first.")
    role = request.args.get("role")
    if (role is not None and claims["role"] != role) or (
            request.args.get("only") == "customers" and claims["tenant"] == SYSTEM_TENANT):
        raise Refused(403, "not_allowed", "You are not allowed to do this.")
    if request.headers.get("X-Expected-Tenant", claims["tenant"]) != claims["tenant"]:
        raise Refused(409, "other_customer", "Another customer is logged in.")
    response = app.response_class(status=204)
    response.headers["X-Uretos-Tenant"] = claims["tenant"]
    response.headers["X-Uretos-User"] = claims["sub"]
    response.headers["X-Uretos-Role"] = claims["role"]
    response.headers["X-Uretos-Expires"] = str(claims["exp"])  # an open stream must not outlive the token
    return response


@app.route(f"{BASE}/password", methods=["POST"])
def change_password():
    """Changes the own password and ends all other logins of the user."""
    tenant_id, session = _require_session()
    current, new = _body("current_password", "new_password")
    user = session["user"]
    problem = passwords.problem_with(new, user["email"])
    if problem or new == current:
        raise Refused(400, "weak_password", problem or "The new password must be different.")
    _check_password(tenant_id, user["email"], current)
    user = command("uretos.user.command.set_password", tenant_id, {
        "user_id": user["user_id"], "password_hash": passwords.hash_password(new),
        "must_change_password": False, "keep_session_id": session["session_id"],
    }, "uretos.user.event.password_set", "uretos.user.event.set_password_failed")["user"]
    return _with_token(tenant_id, user, session["session_id"])


@app.route(f"{BASE}/logout", methods=["POST"])
def logout():
    tenant_id, _, secret = request.cookies.get(SESSION_COOKIE, "").partition(".")
    if tenant_id and secret:
        try:
            command("uretos.user.command.end_session", tenant_id, {"secret_hash": tokens.hash_secret(secret)},
                    "uretos.user.event.session_ended", "uretos.user.event.end_session_failed")
        except Rejected:
            pass  # already ended
        except Unavailable:
            log.error("Session could not be ended, it runs out by itself")
    response = jsonify({"status": "logged_out"})
    _log_out(response)
    return response


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
