"""
Everything the admin panel asks uretOS, over the same REST endpoints as any other client.

The login lives in the cookies of this client, on the server side of the panel: one client per
browser session, never shared, and the browser never sees the cookies.
"""
import os
from urllib.parse import quote

import requests

URETOS_URL = os.environ.get("URETOS_URL", "http://localhost:8888").rstrip("/")
GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://localhost:8080").rstrip("/")
TIMEOUT_SECONDS = 30
PROVISIONING_TIMEOUT_SECONDS = 120  # a new customer gets an own database


class UretosError(Exception):
    """The message can be shown to the user."""


class NotLoggedIn(UretosError):
    pass


def _send(session, method, url, body=None, timeout=TIMEOUT_SECONDS):
    try:
        response = session.request(method, url, json=body, timeout=timeout)
    except requests.RequestException as error:
        raise UretosError(f"uretOS is not reachable ({type(error).__name__}).") from None
    try:
        data = response.json() if response.content else {}
    except ValueError:
        data = {}
    if response.ok:
        return data
    message = data.get("error") if isinstance(data, dict) else None
    error = NotLoggedIn if response.status_code == 401 else UretosError
    raise error(message or f"uretOS answered with status {response.status_code}.")


class UretosClient:
    def __init__(self):
        self._session = requests.Session()

    # --- login ---
    def login(self, email, password):
        body = {"email": email, "password": password}
        return _send(self._session, "POST", f"{URETOS_URL}/api/v1/auth/system/login", body)["user"]

    def logout(self):
        _send(self._session, "POST", f"{URETOS_URL}/api/v1/auth/logout")

    def _admin(self, method, path, body=None):
        url = f"{URETOS_URL}/api/v1/admin{path}"
        try:
            return _send(self._session, method, url, body)
        except NotLoggedIn:  # the session JWT is valid for 15 minutes only
            _send(self._session, "POST", f"{URETOS_URL}/api/v1/auth/refresh")
            return _send(self._session, method, url, body)

    # --- customers and connector boxes, still without a login at the gateway ---
    def tenants(self):
        return _send(requests, "GET", f"{GATEWAY_URL}/v1/tenants")

    def create_tenant(self, tenant_id):
        return _send(requests, "POST", f"{GATEWAY_URL}/v1/tenants", {"tenant_id": tenant_id}, PROVISIONING_TIMEOUT_SECONDS)

    def boxes(self):
        return _send(requests, "GET", f"{GATEWAY_URL}/v1/connector-boxes")

    def create_box(self, tenant_id, hardware_id, mac_address):
        return _send(requests, "POST", f"{GATEWAY_URL}/v1/connector-boxes",
                     {"tenant_id": tenant_id, "hardware_id": hardware_id, "mac_address": mac_address})

    # --- licences ---
    def licences(self):
        return self._admin("GET", "/licences")["licences"]

    def issue_licence(self, tenant_id, max_workplaces):
        return self._admin("POST", f"/tenants/{quote(tenant_id)}/licence", {"max_workplaces": max_workplaces})["activation_key"]

    def update_licence(self, tenant_id, **changes):
        self._admin("PATCH", f"/tenants/{quote(tenant_id)}/licence", changes)

    def replace_key(self, tenant_id):
        return self._admin("POST", f"/tenants/{quote(tenant_id)}/licence/key")["activation_key"]

    def release_workplace(self, tenant_id, workplace_id):
        self._admin("DELETE", f"/tenants/{quote(tenant_id)}/workplaces/{quote(workplace_id)}")

    # --- users ---
    def users(self, tenant_id):
        return self._admin("GET", f"/tenants/{quote(tenant_id)}/users")["users"]

    def create_user(self, tenant_id, email, name, role):
        return self._admin("POST", f"/tenants/{quote(tenant_id)}/users",
                           {"email": email, "name": name, "role": role})["start_password"]

    def update_user(self, tenant_id, user_id, **changes):
        self._admin("PATCH", f"/tenants/{quote(tenant_id)}/users/{quote(user_id)}", changes)

    def delete_user(self, tenant_id, user_id):
        self._admin("DELETE", f"/tenants/{quote(tenant_id)}/users/{quote(user_id)}")

    def reset_password(self, tenant_id, user_id):
        return self._admin("POST", f"/tenants/{quote(tenant_id)}/users/{quote(user_id)}/password")["start_password"]
