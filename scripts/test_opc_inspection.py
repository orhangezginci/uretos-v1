"""Fault test for the OPC inspection: a broken connection must never produce a wrong machine name.

A TCP proxy sits between the inspector and a real (simulated) machine and cuts or freezes the
connection after N bytes. For every N the result must be the real machine or nothing.

Runs inside a connector box container, it changes nothing:
  docker exec -i uretos-connector-box-01 python - < scripts/test_opc_inspection.py
"""
import logging
import os
import socket
import sys
import threading

sys.path.insert(0, os.environ.get("INSPECTOR_DIR", os.getcwd()))
from opc_inspector import inspect_machines  # noqa: E402

logging.disable(logging.CRITICAL)
TARGET = (os.environ.get("OPC_HOST", "machine-lathe-04"), int(os.environ.get("OPC_PORT", "4843")))
CUTS = int(os.environ.get("CUTS", "40"))


class Proxy:
    """Forwards one connection; after `limit` bytes from the machine it closes ("cut") or goes silent ("freeze")."""

    def __init__(self, limit=None, mode="cut"):
        self.limit, self.mode, self.passed = limit, mode, 0
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        client, _ = self.listener.accept()
        server = socket.create_connection(TARGET)
        self.sockets = (client, server)
        threading.Thread(target=self._pump, args=(client, server, False), daemon=True).start()
        self._pump(server, client, True)

    def _pump(self, source, sink, counted):
        try:
            while data := source.recv(4096):
                if counted:
                    self.passed += len(data)
                    if self.limit is not None and self.passed > self.limit:
                        if self.mode == "cut":
                            for s in self.sockets:
                                s.shutdown(socket.SHUT_RDWR)
                        return
                sink.sendall(data)
        except OSError:
            pass

    def close(self):
        self.listener.close()
        for s in getattr(self, "sockets", ()):
            s.close()


def names(limit=None, mode="cut"):
    proxy = Proxy(limit, mode)
    try:
        return [m.name for m in inspect_machines("127.0.0.1", proxy.port, max_machines=50, timeout=0.5)], proxy.passed
    finally:
        proxy.close()


expected, total = names()
print(f"complete read: {expected} ({total} bytes)")
failed = not expected
for mode in ("cut", "freeze"):
    results = {}
    for i in range(CUTS):
        found, _ = names(total * i // CUTS, mode)
        results[str(found)] = results.get(str(found), 0) + 1
    wrong = {k: v for k, v in results.items() if k not in ("[]", str(expected))}
    failed |= bool(wrong)
    print(f"[{'FAIL' if wrong else 'PASS'}] {mode}: {results}")
sys.exit(1 if failed else 0)
