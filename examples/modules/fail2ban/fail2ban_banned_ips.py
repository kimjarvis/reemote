# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the IP addresses banned in the sshd fail2ban jail.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``,
gathers ``Fail2banBannedIps`` for the ``sshd`` jail with per-family elevation
(``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine) and prints
JSON in inventory order. It is read-only; change the jail name to inspect
another configured jail.

``Fail2banBannedIps(jail="sshd")`` runs ``fail2ban-client get sshd banip``,
which needs both the client binary and a jail by that name. This example
assumes fail2ban is already provisioned on its hosts: run the standalone
``provision_fail2ban.py --inventory inventory.json --present True`` first. It
does not install fail2ban, enable ``sshd`` or start the service itself. Because
``gather_fact`` takes no ``when`` parameter, hosts outside the three supported
families are selected out by filtering the host list with ``is_supported``, so
an unsupported host is never connected.

Run it with::

    uv run python examples/modules/fail2ban/fail2ban_banned_ips.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Fail2banBannedIps, InventoryError, validate_inventory

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_fail2ban`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_example_common import gather_example
from provision_fail2ban import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    await gather_example(inventory, Fail2banBannedIps, jail="sshd")


if __name__ == "__main__":
    asyncio.run(main())
