"""Tests the connector box with OPC UA machines that are built differently from our simulator.

Starts small OPC UA servers on localhost, lets the real scan find the machines and the real reader read them.
Only the messages to the gateway are caught. Changes nothing, runs inside a connector box container:
  docker exec -i uretos-connector-box-01 python - < scripts/test_unusual_machines.py
"""
import asyncio
import functools
import logging
import os
import subprocess
import sys

sys.path.insert(0, os.environ.get("BOX_DIR", os.getcwd()))
import main as box  # noqa: E402
import telemetry_poller as poller  # noqa: E402
from asyncua import Server, ua  # noqa: E402
from opc_inspector import inspect_machines  # noqa: E402

logging.disable(logging.CRITICAL)
DI, MACHINERY = "http://opcfoundation.org/UA/DI/", "http://opcfoundation.org/UA/Machinery/"
CUTS = int(os.environ.get("CUTS", "25"))
failed = 0
sent, statuses = [], []


def check(label, actual, expected):
    global failed
    failed += actual != expected
    print(f"[{'PASS' if actual == expected else 'FAIL'}] {label}" + ("" if actual == expected else f": {actual!r} != {expected!r}"))


class Reply:
    status_code, text = 200, ""


poller.requests.post = lambda url, json, headers, timeout: sent.append(json["telemetry"]) or Reply()
poller.requests.patch = lambda url, json, headers, timeout: statuses.append((json["status"], json["error_code"])) or Reply()
poller.POLL_INTERVAL = 0.1


async def serve(port, build, uris=(DI, MACHINERY)):
    server = Server()
    await server.init()
    server.set_endpoint(f"opc.tcp://127.0.0.1:{port}")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    for uri in uris:
        await server.register_namespace(uri)
    ns = await server.register_namespace("http://example.org/machine")
    server.nodes_ = await build(server.nodes.objects, ns)
    await server.start()
    return server


async def identify(machine, ns, serial):
    ident = await machine.add_object(ns, "Identification")
    await ident.add_variable(ns, "Manufacturer", "ACME")
    await ident.add_variable(ns, "SerialNumber", serial)


async def state_machine(machine, ns, name, value):
    await (await machine.add_object(ns, name)).add_variable(ns, "CurrentState", ua.LocalizedText(value))


async def scan(port):
    return await asyncio.to_thread(inspect_machines, "127.0.0.1", port, 50)


async def read(machine, port, seconds=6.0, through=None):
    """Runs the reader with exactly the arguments the box would start it with, until its first message."""
    sent.clear(), statuses.clear()
    owned = box.OwnedMachine("M-1", machine.name, f"opc.tcp://127.0.0.1:{through or port}", machine.node_id, machine.node_name)
    args = box.worker_command(owned)
    args = dict(zip(args[2::2], args[3::2]))
    task = asyncio.create_task(poller.poll_loop("M-1", args["--node-name"], args["--endpoint"], args.get("--node-id")))
    for _ in range(int(seconds / 0.05)):
        await asyncio.sleep(0.05)
        if sent:
            await asyncio.sleep(0.05)
            break
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return sent[0] if sent else None


async def only_machines(objects, ns):
    m = await (await objects.add_object(ns, "Machines")).add_object(ns, "Press 7")
    await identify(m, ns, "P7")
    await m.add_variable(ns, "PartCount", 12)
    await state_machine(m, ns, "MachineryItemState", "Executing")


async def vendor_folder(objects, ns):
    m = await objects.add_object(ns, "Sinumerik")
    await m.add_variable(ns, "Temperature", 41.5)
    await m.add_variable(ns, "DeviceHealth", 1)


async def anywhere(objects, ns):
    m = await (await objects.add_object(ns, "Hall")).add_object(ns, "Robot-3")
    await m.add_variable(ns, "Temperature", 30.0)
    await m.add_variable(ns, "SerialNumber", "R3")


async def two_views(objects, ns):
    """Known in both places, but the temperature only under DeviceSet. A second machine must not get mixed in."""
    machines, devices = await objects.add_object(ns, "Machines"), await objects.add_object(ns, "DeviceSet")
    for name in ("A", "B"):
        m = await machines.add_object(ns, name)
        await identify(m, ns, name)
        await m.add_variable(ns, "Status", "ok")
    d = await devices.add_object(ns, "A")
    await d.add_variable(ns, "Temperature", 50.0)
    await d.add_variable(ns, "DeviceHealth", 2)


async def broken_values(objects, ns):
    m = await (await objects.add_object(ns, "Machines")).add_object(ns, "Odd")
    await identify(m, ns, "O1")
    await m.add_variable(ns, "Temperature", "n/a")
    await m.add_variable(ns, "DeviceHealth", ua.Variant(None, ua.VariantType.Null))
    bad = await m.add_variable(ns, "PartCount", 5)
    await bad.write_value(ua.DataValue(ua.Variant(5, ua.VariantType.Int64), StatusCode=ua.StatusCode(ua.StatusCodes.BadSensorFailure)))
    await m.add_variable(ns, "PowerOnDuration", 7_200_000.0)
    await m.add_variable(ns, "OperationDuration", float("nan"))


async def nothing_known(objects, ns):
    m = await (await objects.add_object(ns, "Machines")).add_object(ns, "Mute")
    await identify(m, ns, "X1")
    await m.add_variable(ns, "Colour", "blue")


async def complete(objects, ns):
    m = await (await objects.add_object(ns, "Machines")).add_object(ns, "Full")
    await identify(m, ns, "F1")
    await m.add_variable(ns, "Temperature", 40.0)
    await m.add_variable(ns, "DeviceHealth", 0)
    await m.add_variable(ns, "PartCount", 3)
    await state_machine(m, ns, "MachineryItemState", "Executing")
    await state_machine(m, ns, "MachineryOperationMode", "Processing")


async def proxy(target, limit, mode):
    """Forwards to the machine; after `limit` bytes from it the connection is cut, goes silent ("freeze") or pauses once ("stall")."""
    passed, writers, stalled = [0], [], []

    async def handle(reader, writer):
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", target)
        writers.extend((writer, up_writer))

        async def pump(source, sink, counted):
            try:
                while data := await source.read(4096):
                    if counted:
                        passed[0] += len(data)
                        if limit is not None and passed[0] > limit:
                            if mode == "stall":
                                if not stalled:
                                    stalled.append(True)
                                    await asyncio.sleep(0.45)
                            else:
                                if mode == "cut":
                                    writer.close(), up_writer.close()
                                return
                    sink.write(data)
                    await sink.drain()
            except (OSError, RuntimeError):
                pass
        await asyncio.gather(pump(reader, up_writer, False), pump(up_reader, writer, True))

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, passed, writers


async def main():
    servers = [await serve(5001, only_machines), await serve(5002, vendor_folder, ("urn:siemens:sinumerik",)),
               await serve(5003, anywhere, ()), await serve(5004, two_views), await serve(5005, broken_values),
               await serve(5006, nothing_known), await serve(5007, complete)]

    (m,) = await scan(5001)
    check("machine without DeviceSet, temperature and health: sends what it has", await read(m, 5001),
          {"parts_produced": 12, "machinery_item_state": "Executing"})
    check("  and reports no status instead of ok", (statuses, m.to_dict()["status"]), ([], None))
    (m,) = await scan(5002)
    check("machine in a vendor folder is read there", await read(m, 5002), {"temperature": 41.5, "status": "error", "error_code": "FAILURE"})
    check("  its status is reported", statuses, [("error", "FAILURE")])
    (m,) = await scan(5003)
    check("machine anywhere in the tree is read there", (m.name, await read(m, 5003)), ("Robot-3", {"temperature": 30.0}))
    a, b = await scan(5004)
    check("machine in two places: values from both, DeviceHealth first", await read(a, 5004),
          {"temperature": 50.0, "status": "warning", "error_code": "CHECK_FUNCTION"})
    check("  never the values of another machine", await read(b, 5004), {"status": "ok"})
    (m,) = await scan(5005)
    check("unreadable values are left out, the others arrive", (await read(m, 5005), statuses), ({"power_on_hours": 2.0}, []))
    (m,) = await scan(5006)
    check("no known value at all: nothing is sent", await read(m, 5006, 1.5), None)

    (m,) = await scan(5007)
    full = await read(m, 5007)
    check("complete machine", full, {"temperature": 40.0, "parts_produced": 3, "machinery_item_state": "Executing",
                                     "machinery_operation_mode": "Processing", "status": "ok"})
    m.node_id = "ns=4;i=99999"
    check("node gone and no DeviceSet: nothing is sent", await read(m, 5007, 1.5), None)
    (m,), (other,) = await scan(5007), await scan(5001)
    m.node_id = other.node_id if other.node_id != m.node_id else "i=85"
    check("node ID now belongs to something else: nothing is sent", await read(m, 5007, 1.5), None)

    (m,) = await scan(5007)
    gate, passed, writers = await proxy(5007, None, "cut")
    poller.Client = functools.partial(poller.Client, timeout=0.3)  # a frozen connection must be noticed within the test
    check("control: the complete message arrives through the proxy in time",
          await read(m, 5007, 1.2, through=gate.sockets[0].getsockname()[1]), full)
    total = passed[0]
    gate.close()
    [w.close() for w in writers]
    for mode in ("cut", "freeze", "stall"):
        wrong, arrived = [], 0
        for i in range(CUTS):
            gate, _, writers = await proxy(5007, total * i // CUTS, mode)
            result = await read(m, 5007, 1.2, through=gate.sockets[0].getsockname()[1])
            arrived += result is not None
            if result not in (None, full):
                wrong.append((i, result))
            gate.close()
            [w.close() for w in writers]
        check(f"connection {mode} at {CUTS} places: complete or nothing ({arrived} complete)", wrong, [])
    for server in servers:
        await server.stop()

    for script, args in (("main.py", []), ("telemetry_poller.py", ["--machine", "M", "--endpoint", "opc.tcp://x"])):
        env = {k: v for k, v in os.environ.items() if k not in ("BOX_HARDWARE_ID", "HARDWARE_ID")}
        run = subprocess.run([sys.executable, script, *args], env=env, capture_output=True, text=True, timeout=20)
        check(f"{script} without box ID: stops with a message", (run.returncode, "BOX_HARDWARE_ID" in run.stderr, "Traceback" in run.stderr), (1, True, False))


asyncio.run(main())
sys.exit(1 if failed else 0)
