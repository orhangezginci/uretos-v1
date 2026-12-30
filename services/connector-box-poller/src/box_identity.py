"""
Woran uretOS diese Box erkennt: ID und MAC-Adresse beim ersten Start, danach nur noch ein eigener Schlüssel.

Die Box denkt sich den Schlüssel selbst aus und behält ihn in KEY_FILE. Niemand muss ihn sehen oder eintippen.
Er geht bei jeder Anfrage an das Gateway mit. uretOS kennt nur seine Prüfsumme.
"""
from __future__ import annotations

import os
import secrets
from pathlib import Path

KEY_FILE = Path(os.environ.get("BOX_KEY_FILE", "/data/box.key"))
NETWORK_DEVICES = Path("/sys/class/net")
MAX_MAC_ADDRESSES = 32


def _read_key() -> str:
    try:
        return KEY_FILE.read_text().strip()
    except FileNotFoundError:
        return ""


def new_key() -> str:
    """Erst vollständig schreiben, dann umbenennen: Auch wenn der Strom ausfällt, ist nie ein halber Schlüssel da."""
    key = secrets.token_urlsafe(32)
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    draft = KEY_FILE.with_suffix(".new")
    with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        file.write(key)
        file.flush()
        os.fsync(file.fileno())
    draft.replace(KEY_FILE)
    folder = os.open(KEY_FILE.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
    return key


def auth_headers() -> dict[str, str]:
    """Jedes Mal frisch gelesen, damit auch laufende Telemetrie-Poller einen neuen Schlüssel sofort benutzen."""
    return {"Authorization": f"Bearer {_read_key() or new_key()}"}


def mac_addresses() -> list[str]:
    """Alle Netzwerkanschlüsse der Box, echte vor virtuellen. Einer davon muss in uretOS eingetragen sein."""
    found = []
    for device in sorted(NETWORK_DEVICES.glob("*"), key=lambda d: (not (d / "device").exists(), d.name)):
        try:
            mac = (device / "address").read_text().strip()
        except OSError:
            continue
        if len(mac) == 17 and mac != "00:00:00:00:00:00" and mac not in found:
            found.append(mac)
    return found[:MAX_MAC_ADDRESSES]
