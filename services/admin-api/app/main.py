"""
admin-api

What only a super_admin may do: customers, connector boxes, licences, activation keys, workplaces and the users
of every customer.
No database access, everything goes over RabbitMQ. Traefik lets a request through only after auth-api
has confirmed the login, and hands on who it is in the X-Uretos-* headers.

Activation keys and start passwords are created here and returned exactly once. Only their hashes
travel over RabbitMQ.
"""
from __future__ import annotations

import logging
import secrets

from argon2 import PasswordHasher
from flask import Flask, jsonify, request

from activation_key import ALPHABET, generate_key, hash_key, normalize_key
import operations
from bus import Rejected, Unavailable, command, query

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("pika").setLevel(logging.WARNING)
log = logging.getLogger("admin-api")

BASE = "/api/v1/admin"
TENANT = f"{BASE}/tenants/<tenant_id>"

# error_code -> HTTP status (everything else: 409)
ERROR_STATUS = {
    "invalid_licence": 400, "invalid_user": 400, "invalid_request": 400,
    "tenant_not_created": 400, "box_not_created": 400, "invalid_mac": 400,
    "tenant_not_found": 404, "box_not_found": 404, "licence_not_found": 404, "workplace_not_found": 404, "user_not_found": 404,
}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
_hasher = PasswordHasher()  # argon2id


@app.before_request
def _only_super_admins():
    """Traefik has already checked this. Asked again, so that a mistake in the routing opens nothing."""
    if request.path != f"{BASE}/healthz" and request.headers.get("X-Uretos-Role") != "super_admin":
        return jsonify({"error": "You are not allowed to do this.", "error_code": "not_allowed"}), 403
    return None


@app.after_request
def _not_cached(response):
    response.headers["Cache-Control"] = "no-store"
    if request.method != "GET":
        log.info("%s %s by %s: %s", request.method, request.path, request.headers.get("X-Uretos-User"), response.status_code)
    return response


@app.errorhandler(Rejected)
def _on_rejected(e: Rejected):
    return jsonify({"error": e.reason, "error_code": e.code}), ERROR_STATUS.get(e.code, 409)


@app.errorhandler(Unavailable)
def _on_unavailable(_e):
    return jsonify({"error": "uretOS does not answer at the moment.", "error_code": "unavailable"}), 503


def _body(allowed: tuple) -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) - set(allowed):
        code = "invalid_user" if "/users" in request.path else "invalid_licence" if "/licence" in request.path else "invalid_request"
        raise Rejected(code, f"A JSON object with these fields is expected: {', '.join(allowed)}")
    return data


def _licence_command(tenant_id: str, action: str, event: str, data: dict) -> dict:
    return command(f"uretos.licence.command.{action}", tenant_id, data,
                   f"uretos.licence.event.{event}", f"uretos.licence.event.{action}_failed")


def _user_command(tenant_id: str, action: str, event: str, data: dict) -> dict:
    return command(f"uretos.user.command.{action}", tenant_id, data,
                   f"uretos.user.event.{event}", f"uretos.user.event.{action}_failed")["user"]


def _start_password() -> str:
    """60 random bits, easy to read out. It has to be changed at the first login."""
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(3)).lower()


@app.route(f"{BASE}/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok", "service": "admin-api"})


# --- customers and connector boxes -------------------------------------------------------------------

def _texts(*fields: str) -> dict:
    data = _body(fields)
    for field in fields:
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise Rejected("invalid_request", f"'{field}' is required.")
    return {field: data[field].strip() for field in fields}


@app.route(f"{BASE}/tenants", methods=["GET"])
def list_tenants():
    return jsonify({"tenants": operations.list_tenants()})


@app.route(f"{BASE}/tenants", methods=["POST"])
def create_tenant():
    return jsonify({"tenant": operations.create_tenant(**_texts("tenant_id"))}), 201


@app.route(f"{BASE}/connector-boxes", methods=["GET"])
def list_boxes():
    return jsonify({"connector_boxes": operations.list_boxes()})


@app.route(f"{BASE}/connector-boxes", methods=["POST"])
def create_box():
    return jsonify({"connector_box": operations.create_box(**_texts("tenant_id", "hardware_id", "mac_address"))}), 201


@app.route(f"{BASE}/connector-boxes/<box_id>", methods=["PATCH"])
def update_box(box_id: str):
    return jsonify({"connector_box": operations.update_box(box_id, _body(("blocked",)))})


@app.route(f"{BASE}/connector-boxes/<box_id>/pairing", methods=["POST"])
def allow_pairing(box_id: str):
    return jsonify({"connector_box": operations.allow_pairing(box_id, **_texts("mac_address"))})


# --- licences ---------------------------------------------------------------------------------------

@app.route(f"{BASE}/licences", methods=["GET"])
def list_licences():
    return jsonify(query("uretos.licence.query.list", "system", {}))


@app.route(f"{TENANT}/licence", methods=["POST"])
def issue_licence(tenant_id: str):
    key = generate_key()
    licence = _licence_command(tenant_id, "issue", "issued", {
        **_body(("max_workplaces",)), "key_hash": hash_key(normalize_key(key))})
    return jsonify({"licence": licence, "activation_key": key}), 201


@app.route(f"{TENANT}/licence", methods=["PATCH"])
def update_licence(tenant_id: str):
    return jsonify({"licence": _licence_command(tenant_id, "update", "updated", _body(("max_workplaces", "status")))})


@app.route(f"{TENANT}/licence/key", methods=["POST"])
def replace_key(tenant_id: str):
    key = generate_key()
    licence = _licence_command(tenant_id, "replace_key", "key_replaced", {"key_hash": hash_key(normalize_key(key))})
    return jsonify({"licence": licence, "activation_key": key}), 201


@app.route(f"{TENANT}/workplaces/<workplace_id>", methods=["DELETE"])
def release_workplace(tenant_id: str, workplace_id: str):
    return jsonify({"licence": _licence_command(
        tenant_id, "release_workplace", "workplace_released", {"workplace_id": workplace_id})})


# --- users ------------------------------------------------------------------------------------------

@app.route(f"{TENANT}/users", methods=["GET"])
def list_users(tenant_id: str):
    return jsonify(query("uretos.user.query.list", tenant_id, {"tenant_id": tenant_id}))


@app.route(f"{TENANT}/users", methods=["POST"])
def create_user(tenant_id: str):
    password = _start_password()
    user = _user_command(tenant_id, "create", "created", {
        **_body(("email", "name", "role")), "password_hash": _hasher.hash(password)})
    return jsonify({"user": user, "start_password": password}), 201


@app.route(f"{TENANT}/users/<user_id>", methods=["PATCH"])
def update_user(tenant_id: str, user_id: str):
    changes = _body(("email", "name", "role", "status"))
    return jsonify({"user": _user_command(tenant_id, "update", "updated", {**changes, "user_id": user_id})})


@app.route(f"{TENANT}/users/<user_id>", methods=["DELETE"])
def delete_user(tenant_id: str, user_id: str):
    return jsonify({"user": _user_command(tenant_id, "delete", "deleted", {"user_id": user_id})})


@app.route(f"{TENANT}/users/<user_id>/password", methods=["POST"])
def reset_password(tenant_id: str, user_id: str):
    """A new start password, all logins of the user end."""
    password = _start_password()
    user = _user_command(tenant_id, "set_password", "password_set", {
        "user_id": user_id, "password_hash": _hasher.hash(password), "must_change_password": True})
    return jsonify({"user": user, "start_password": password}), 201


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
