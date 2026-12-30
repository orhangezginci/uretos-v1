"""
Test of the real box software: plug in, power on, nothing else. It has to pair by itself, survive restarts and
replacements, and stop when it is blocked. Started by test_box_key.sh, never against the running uretOS.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time

import requests

URL, NAME, ORIGIN = os.environ["URETOS_URL"], os.environ["TEST_NAME"], os.environ.get("TEST_ORIGIN", "http://shell.test")
MAC, OTHER_MAC = "02:42:AC:00:00:11", "02:42:AC:00:00:12"
BOX, MACHINE, VOLUME = f"{NAME}-box", f"{NAME}-machine", f"{NAME}-box-data"
PASSWORD = "geheim-Root-1"
failures, keys = 0, set()


def check(ok, title, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {title}" + ("" if ok else f"  -> {detail}"), flush=True)


def docker(*command, must=True):
    done = subprocess.run(["docker", *command], capture_output=True, text=True)
    if must and done.returncode:
        raise SystemExit(f"docker {' '.join(command)}: {done.stderr}")
    return done.stdout + done.stderr


def session(path, body):
    client = requests.Session()
    client.headers["Origin"] = ORIGIN
    client.post(f"{URL}/api/v1{path}", json=body, timeout=60)
    return client


def api(client, method, path, body=None):
    response = client.request(method, f"{URL}/api/v1{path}", json=body, timeout=60)
    return response.json() if response.content else {}


def wait(condition, seconds=60):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if condition():
                return True
        except requests.ConnectionError:
            pass
        time.sleep(1)
    return False


all_logs = []


def start_box():
    """What the customer does: power on. The box shares the network of the machine, so it finds it by mDNS."""
    if docker("ps", "-aq", "--filter", f"name=^{BOX}$").strip():
        all_logs.append(docker("logs", BOX))
        docker("rm", "-f", BOX)
    docker("run", "-d", "--name", BOX, "--network", f"container:{MACHINE}", "-v", f"{VOLUME}:/data", "-e", "BOX_HARDWARE_ID=box-1",
           "-e", f"GATEWAY_URL=http://{NAME}-gateway:8080", "-e", "INITIAL_CLAIM_DELAY_SECONDS=1", "-e", "POLL_INTERVAL_SECONDS=2",
           os.environ["BOX_IMAGE"])


def key():
    value = docker("exec", BOX, "cat", "/data/box.key").strip()
    keys.add(value)
    return value


def registered():
    return next(b for b in api(root, "GET", "/admin/connector-boxes")["connector_boxes"] if b["hardware_id"] == "box-1")


def machines():
    return [m["machine_id"] for b in api(anna, "GET", "/shopfloor").get("boxes", []) for m in b["machines"]]


arrived = []


def listen():
    with anna.get(f"{URL}/api/v1/shopfloor/stream", stream=True, timeout=600) as response:
        for line in response.iter_lines():
            if line.startswith(b"data:") and json.loads(line[5:]).get("type") == "telemetry_update":
                arrived.append(time.time())


def data_arrives(seconds=60):
    since = time.time()
    return wait(lambda: arrived and arrived[-1] > since, seconds)


def data_stops(seconds=60, quiet=12):
    return wait(lambda: time.time() - arrived[-1] > quiet, seconds)


try:
    wait(lambda: requests.get(f"{URL}/api/v1/auth/healthz", headers={"Origin": ORIGIN}, timeout=5).status_code == 200)
    subprocess.run(["docker", "exec", "-i", os.environ["AUTH_CONTAINER"], "python", "create_super_admin.py"],
                   input=f"root@uretos.de\nRoot\n{PASSWORD}\n{PASSWORD}\n", text=True, capture_output=True, check=True)
    root = session("/auth/system/login", {"email": "root@uretos.de", "password": PASSWORD})
    licence = api(root, "POST", "/admin/tenants/firma-a/licence", {"max_workplaces": 5})["activation_key"]
    anna = session("/auth/activate", {"key": licence, "name": "PC"})
    api(anna, "POST", "/auth/first-admin", {"email": "x@firma-a.de", "name": "X", "password": "geheim-Anna-1"})
    docker("run", "-d", "--name", MACHINE, "--network", NAME, "--mac-address", MAC, "-e", "MACHINE_NAME=CNC-LATHE-01", "-e", "MANUFACTURER=Test",
           "-e", "MODEL=T1", "-e", "SERIAL=SN-1", "-e", "PORT=4840", os.environ["MACHINE_IMAGE"])

    print("--- first start")
    start_box()
    check(wait(lambda: "nimmt diese Box nicht an" in docker("logs", BOX)), "uretOS does not know the box yet, it keeps trying", docker("logs", BOX))
    check(MAC.lower() in docker("logs", BOX), "its log names the MAC address to enter")
    first_key = key()
    check(len(first_key) == 43 and docker("exec", BOX, "stat", "-c", "%a", "/data/box.key").strip() == "600", "it has made its own key, readable only by itself")
    api(root, "POST", "/admin/connector-boxes", {"tenant_id": "firma-a", "hardware_id": "box-1", "mac_address": OTHER_MAC})
    time.sleep(12)
    check(registered()["status"] == "pending_pairing", "a box with another MAC address stays outside")
    api(root, "POST", f"/admin/connector-boxes/{registered()['box_id']}/pairing", {"mac_address": MAC})
    check(wait(lambda: registered()["status"] == "paired"), "with the right one it pairs by itself", docker("logs", BOX))
    check(wait(lambda: len(machines()) == 1), "it registers its machine", docker("logs", BOX))
    box_id, machine = registered()["box_id"], machines()
    threading.Thread(target=listen, daemon=True).start()
    check(data_arrives(), "and measurements arrive in the browser", docker("logs", BOX))

    print("--- restarts")
    start_box()
    check(data_arrives() and key() == first_key, "after an update of the box software it goes on with the same key", docker("logs", BOX))
    check("Pairing erfolgreich" not in docker("logs", BOX), "without pairing again")
    docker("restart", "-t", "1", f"{NAME}-gateway")
    time.sleep(3)
    check(data_arrives(), "after a restart of the gateway as well", docker("logs", BOX))
    docker("stop", "-t", "1", f"{NAME}-connector-box-query")
    time.sleep(6)
    check(data_arrives(20), "no gap while the box service restarts", docker("logs", f"{NAME}-gateway")[-1500:])
    docker("start", f"{NAME}-connector-box-query")
    time.sleep(5)

    print("--- blocked")
    api(root, "PATCH", f"/admin/connector-boxes/{box_id}", {"blocked": True})
    check(data_stops(), "a blocked box sends nothing any more")
    check(wait(lambda: "telemetry_poller" not in docker("exec", BOX, "sh", "-c", "cat /proc/[0-9]*/cmdline | tr '\\0' ' '")), "it has stopped reading the machine")
    api(root, "PATCH", f"/admin/connector-boxes/{box_id}", {"blocked": False})
    check(data_arrives() and key() == first_key, "active again, it goes on by itself", docker("logs", BOX))

    print("--- pair again and replace")
    api(root, "POST", f"/admin/connector-boxes/{box_id}/pairing", {"mac_address": MAC})
    check(wait(lambda: key() != first_key and registered()["status"] == "paired"), "the same box makes a new key by itself", docker("logs", BOX))
    check(data_arrives(), "and goes on", docker("logs", BOX))
    docker("rm", "-f", BOX)
    docker("volume", "rm", VOLUME)
    start_box()
    check(wait(lambda: "nimmt diese Box nicht an" in docker("logs", BOX)), "a box with the same ID and MAC address but without the key stays outside")
    time.sleep(6)
    check(not data_arrives(8), "and brings no data")
    api(root, "POST", f"/admin/connector-boxes/{box_id}/pairing", {"mac_address": MAC})
    check(data_arrives(), "after \"Pair again\" it takes over by itself", docker("logs", BOX))
    check(machines() == machine and registered()["box_id"] == box_id, "with the same machine, so the history goes on", machines())

    print("--- secrets")
    key()
    logs = "".join(all_logs) + "".join(docker("logs", f"{NAME}-{c}") for c in
                                       ("box", "gateway", "connector-box-command", "connector-box-query", "db", "rabbitmq", "admin"))
    check(len(keys) == 3 and not [k for k in keys if k in logs], "no key is in any log", len(keys))
    check(not re.search(r"[0-9a-f]{64}", logs), "and no hash of one", re.findall(r".{60}[0-9a-f]{64}", logs)[:2])
finally:
    docker("rm", "-f", BOX, must=False)
    docker("volume", "rm", VOLUME, must=False)

print(f"\n{'OK' if not failures else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
