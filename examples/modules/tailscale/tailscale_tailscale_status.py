# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather normalized Tailscale daemon and node status from the real inventory.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
gathers ``TailscaleStatus`` twice on every host: once unprivileged as the
inventory user and once elevated with the family's escalation tool (``sudo`` on
Ubuntu and RedHat, ``doas`` on Alpine). Pass ``--su`` to also gather with
``su=True``; that path needs the inventory entry's ``privilege`` credentials and
is opt-in because the demo inventory configures none. The results print as JSON
in inventory order. It is read-only.

This example assumes Tailscale is already provisioned on the hosts: run the
standalone ``provision_tailscale.py --inventory inventory.json --present True``
first. This example does not provision it. Every read answers cleanly (with the
logged-out backend state) on a node that was never authenticated.

Run it with::

    uv run python examples/modules/tailscale/tailscale_tailscale_status.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    TailscaleStatus,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_tailscale`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_tailscale import inventory_parser, privilege_kwargs


async def gather_entries(
    entries: list[dict[str, Any]], **kwargs: Any
) -> dict[str, Any]:
    """Gather the status fact over entries and close every host."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        return await gather_fact(hosts, TailscaleStatus, **kwargs)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "--su",
        action="store_true",
        help="also gather with su=True (requires inventory privilege credentials)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        results = await gather_entries(inventory)
        elevated: dict[str, Any] = {}
        groups: dict[str, list[dict[str, Any]]] = {}
        for entry in inventory:
            groups.setdefault(entry["family"], []).append(entry)
        for family, entries in groups.items():
            elevated.update(
                await gather_entries(entries, **privilege_kwargs(family))
            )
        su_results: dict[str, Any] = {}
        if args.su:
            su_results = await gather_entries(inventory, su=True)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    for entry in inventory:
        name = entry["host"]
        print(f"== {name}: TailscaleStatus ==")
        print(json.dumps(results[name], indent=2))
        print(f"== {name}: TailscaleStatus (elevated) ==")
        print(json.dumps(elevated[name], indent=2))
        if args.su:
            print(f"== {name}: TailscaleStatus (su) ==")
            print(json.dumps(su_results[name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
