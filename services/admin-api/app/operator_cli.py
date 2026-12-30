"""
Customers and boxes from the command line of the server, for scripts. Needs no login: whoever may start
programs in this container controls uretOS anyway. Prints JSON.

  docker compose exec -T admin-api python operator_cli.py create-tenant <tenant_id>
  docker compose exec -T admin-api python operator_cli.py create-box <tenant_id> <hardware_id> <mac_address>
  docker compose exec -T admin-api python operator_cli.py allow-pairing <hardware_id> <mac_address>
  docker compose exec -T admin-api python operator_cli.py boxes [tenant_id]
  docker compose exec -T admin-api python operator_cli.py machines <tenant_id>
"""
from __future__ import annotations

import json
import logging
import sys

import operations
from bus import Rejected, Unavailable, query

logging.getLogger("pika").setLevel(logging.CRITICAL)


def boxes(tenant_id: str | None = None) -> list:
    return [box for box in operations.list_boxes() if tenant_id in (None, box["tenant_id"])]


def allow_pairing(hardware_id: str, mac_address: str) -> dict:
    box = next((box for box in operations.list_boxes() if box["hardware_id"] == hardware_id), None)
    if box is None:
        raise Rejected("box_not_found", "Connector box not found.")
    return operations.allow_pairing(box["box_id"], mac_address)


def machines(tenant_id: str) -> list:
    return query("uretos.machine.query.list", tenant_id, {"tenant_id": tenant_id})["machines"]


COMMANDS = {"create-tenant": operations.create_tenant, "create-box": operations.create_box,
            "allow-pairing": allow_pairing, "boxes": boxes, "machines": machines}

if __name__ == "__main__":
    name, *arguments = sys.argv[1:] or [""]
    if name not in COMMANDS:
        sys.exit(__doc__)
    try:
        print(json.dumps(COMMANDS[name](*arguments)))
    except TypeError:
        sys.exit(__doc__)
    except Rejected as e:
        sys.exit(e.reason)
    except Unavailable:
        sys.exit("uretOS does not answer.")
