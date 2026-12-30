"""Tests how a connector box keeps the server's machine ID apart from the OPC name. No network, changes nothing.

Runs inside a connector box container:
  docker exec -i uretos-connector-box-01 python - < scripts/test_box_machine_ids.py
"""
import logging
import os
import sys

sys.path.insert(0, os.environ.get("BOX_DIR", os.getcwd()))
import main as box  # noqa: E402
from opc_inspector import MachineIdentity  # noqa: E402

logging.disable(logging.CRITICAL)
failed = 0


def check(label, actual, expected):
    global failed
    failed += actual != expected
    print(f"[{'PASS' if actual == expected else 'FAIL'}] {label}" + ("" if actual == expected else f": {actual!r} != {expected!r}"))


def machine(name, serial=None, maker="DMG", port=4840):
    return MachineIdentity(name=name, serial=serial, manufacturer=maker, machine_id=name, endpoint_url=f"opc.tcp://h:{port}")


def scan(*machines):
    return box.machines_by_key(list(machines))


class Gateway:
    """Recognises machines by serial number, like the server will; `answer` replaces the reply."""

    def __init__(self):
        self.ids, self.answer, self.requests = {}, None, []

    def post(self, url, json, timeout, headers=None):
        self.requests.append(json["machines"])
        status, body = self.answer(json["machines"]) if self.answer else (200, {"machines": [
            {"machine_id": self.ids.setdefault(m["serial"] or m["name"], f"M-{len(self.ids) + 1}"), "name": m["name"]}
            for m in json["machines"]]})

        class Response:
            status_code, text = status, str(body)

            def json(self):
                if body is None:
                    raise ValueError("no JSON")
                return body
        return Response()


class Process:
    started, stopped = [], []

    def __init__(self, args):
        self.args, self.code = args, None
        self.started.append(args)

    def poll(self):
        return self.code

    def terminate(self):
        self.code = 0
        self.stopped.append(self.args)

    def wait(self, timeout):
        return 0


gateway = Gateway()
box.requests.post = gateway.post
box.subprocess.Popen = Process
ids = lambda owned: sorted((o.machine_id, o.name) for o in owned.values())

owned, taken, workers = {}, {}, {}
a, b = machine("A", "S1"), machine("B", "S2", port=4841)
box.claim_new_machines(owned, scan(a, b), 5, taken, 0)
check("claimed machines keep the server's IDs", ids(owned), [("M-1", "A"), ("M-2", "B")])
box.run_workers(workers, list(owned.values()))
check("worker gets ID, node name and endpoint", Process.started[0][2:], ["--machine", "M-1", "--node-name", "A", "--endpoint", "opc.tcp://h:4840"])
box.sync_owned_machines(owned, scan(a, b))
box.run_workers(workers, list(owned.values()))
check("unchanged machines keep their workers", (len(Process.started), len(Process.stopped)), (2, 0))

renamed = machine("A new", "S1")
box.sync_owned_machines(owned, scan(renamed, b))
check("a renamed machine keeps its ID, even with a full box", ids(owned), [("M-1", "A new"), ("M-2", "B")])
box.run_workers(workers, list(owned.values()))
check("only its worker restarts, with the new name", ([p[3] for p in Process.stopped], Process.started[-1][5]), (["M-1"], "A new"))

box.sync_owned_machines(owned, scan(machine("A new", "S1", port=4899), b))
box.run_workers(workers, list(owned.values()))
check("a new endpoint restarts the worker", Process.started[-1][7], "opc.tcp://h:4899")
workers["M-2"].code = 1
box.run_workers(workers, list(owned.values()))
check("a crashed worker is started again", Process.started[-1][3], "M-2")

gateway.ids["A new"] = "M-1"
box.sync_owned_machines(owned, scan(machine("A new"), b))
check("missing serial number: recognised by name", ids(owned), [("M-1", "A new"), ("M-2", "B")])
box.sync_owned_machines(owned, scan(renamed, b))
check("serial number is back: still the same machine", ids(owned), [("M-1", "A new"), ("M-2", "B")])
box.sync_owned_machines(owned, scan(b))
check("a machine that is offline stays owned", ids(owned), [("M-1", "A new"), ("M-2", "B")])

check("same serial number twice: both by name", sorted(scan(machine("X", "S9"), machine("Y", "S9"))), ["name:X", "name:Y"])
check("same serial number, other manufacturer: different", len(scan(machine("X", "S9"), machine("Y", "S9", "Hermle"))), 2)

listener = box.OpcUaMdnsListener()
listener._endpoints = {"new name": ("h", 4840), "old name": ("h", 4840), "other": ("h", 4841)}
check("old and new mDNS name of one endpoint: read once", listener.get_endpoints(), [("h", 4840), ("h", 4841)])
twice = scan(machine("X", "S9"), machine("X", "S9", port=4841))
check("one machine at two addresses is not a shared serial number", [(k, m.serial_unique) for k, m in twice.items()], [("serial:dmg|s9", True)])

duplicates = scan(machine("X", "S9"), machine("Y", "S9"), machine("Z", "S8"))
check("the server is told about shared serial numbers", [m.to_dict()["serial_unique"] for m in duplicates.values()], [False, False, True])

swap, swap_workers = {}, {}
p, q = machine("P", "S5"), machine("Q", "S6", port=4841)
box.claim_new_machines(swap, scan(p, q), 5, {}, 0)
old_id = swap["serial:dmg|s5"].machine_id
box.run_workers(swap_workers, list(swap.values()))
box.sync_owned_machines(swap, scan(q))
check("no answer from the endpoint: machine stays owned", "serial:dmg|s5" in swap, True)
replacement = machine("P", "S55")
box.sync_owned_machines(swap, scan(replacement, q))
box.run_workers(swap_workers, list(swap.values()))
check("replaced machine: released, its worker stops", (sorted(swap), old_id in swap_workers), (["serial:dmg|s6"], False))
box.claim_new_machines(swap, scan(replacement, q), 5, {}, 0)
check("the replacement gets its own ID", swap["serial:dmg|s55"].machine_id != old_id, True)

before = ids(owned)
gateway.answer = lambda ms: (400, {"error_code": "machine_ambiguous"})
later = {}
box.claim_new_machines(owned, scan(renamed, b, machine("C")), 5, later, 7)
check("ambiguous machine: not claimed, tried again later", (ids(owned), later), (before, {"name:C": 7}))
for label, answer in {
    "reply without IDs": lambda ms: (200, {"machines": []}),
    "reply without JSON": lambda ms: (200, None),
    "server error": lambda ms: (500, {}),
}.items():
    gateway.answer = answer
    box.sync_owned_machines(owned, scan(renamed, b))
    box.claim_new_machines(owned, scan(renamed, b, machine("C", "S3")), 5, {}, 0)
    check(f"{label}: nothing changes", ids(owned), before)

gateway.answer = lambda ms: (409, {"error_code": "machine_taken"}) if any(m["serial"] == "S2" for m in ms) else (200, {"machines": [{"machine_id": "M-1"}]})
box.sync_owned_machines(owned, scan(renamed, b))
check("only the machine taken by another box is given up", ids(owned), [("M-1", "A new")])
box.run_workers(workers, list(owned.values()))
check("its worker is stopped", sorted(workers), ["M-1"])
sys.exit(1 if failed else 0)
