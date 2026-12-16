# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Locate the Ruff executable on every inventory host.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``,
materializes one ``Host`` per entry, and gathers ``RuffPath`` concurrently. The
fact uses the shell builtin ``command -v`` and returns the executable path or
``None`` when Ruff is not on ``PATH``. Connections are closed in ``finally`` and
answers are printed in inventory order as JSON.

This example assumes Ruff is already provisioned on every host: run the
standalone ``provision_ruff.py --inventory inventory.json --present True``
first. It does not provision Ruff itself and covers all three supported
families. It is read-only, so it leaves no artifacts and needs no cleanup.

Run it with::

    uv run python examples/modules/ruff/ruff_path.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    RuffPath,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_ruff`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_ruff import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        hosts = [Host.from_inventory(entry) for entry in inventory]
        paths = await gather_fact(hosts, RuffPath)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: RuffPath ==")
        print(json.dumps(paths[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
