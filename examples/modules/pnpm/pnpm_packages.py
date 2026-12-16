# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``pnpm.PnpmPackages`` on the demo hosts.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``),
validates it up front with ``validate_inventory``, gathers the globally
installed packages with ``gather_fact``, and prints each host's entries as JSON.
An entry carries the package ``name`` and the ``version`` pnpm reports; linked
local packages keep values such as ``link:../local``. The read-only example
makes no host changes.

Pass ``directory=...`` to ``PnpmPackages.process`` to inspect one project tree
instead of the global one; the project-scoped ``pnpm_packages_op.py`` example
exercises that form through the operation. Only dependencies, devDependencies
and optionalDependencies declared by the manifest are reported; pnpm's
unsavedDependencies group is deliberately excluded.

This example assumes pnpm is already provisioned on every host: run the
standalone ``provision_pnpm.py --inventory inventory.json --present True``
first. It does not provision pnpm itself, and all three supported families are
gathered unfiltered.

Run it with::

    uv run python examples/modules/pnpm/pnpm_packages.py --inventory inventory.json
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
    PnpmPackages,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_pnpm`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pnpm import inventory_parser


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
        packages = await gather_fact(hosts, PnpmPackages)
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
        print(f"== {host.name}: pnpm.PnpmPackages ==")
        print(json.dumps(packages[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
