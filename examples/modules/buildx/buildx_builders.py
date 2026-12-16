# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather ``buildx.BuildxBuilders`` on real Ubuntu, RedHat and Alpine hosts.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
gathers the Docker Buildx builder instances and their nodes from every supported
host concurrently with ``gather_fact``. All three reemote host families are
covered: each family's hosts are gathered with that family's escalation tool
(``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine). The fact is
read-only: it runs ``docker buildx ls --no-trunc`` and parses the table into a
mapping keyed by builder name, with each builder's driver, aggregate status,
platforms, first endpoint and selected flag. Results are printed in inventory
order as JSON.

The example makes no host changes and assumes Docker and Buildx are already
provisioned: run ``provision_buildx.py --inventory inventory.json --present
True`` first. This example does not provision them.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines before running this example. Every opened connection
is closed in ``finally``.

Run it with::

    uv run python examples/modules/buildx/buildx_builders.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    BuildxBuilders,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_buildx`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_buildx import SUPPORTED_FAMILIES, inventory_parser, privilege_kwargs


async def _gather_by_family(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Gather the builders fact with each family's escalator."""
    results: dict[str, Any] = {}
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            results.update(
                await gather_fact(
                    hosts, BuildxBuilders, **privilege_kwargs(family)
                )
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
    return results


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        supported = [
            entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
        ]
        unsupported = [
            entry["host"]
            for entry in inventory
            if entry.get("family") not in SUPPORTED_FAMILIES
        ]
        if unsupported:
            print(
                "\n== Skipped (unsupported family): " + ", ".join(unsupported) + " =="
            )
        if not supported:
            print(
                "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
                "nothing to read =="
            )
            return

        builders = await _gather_by_family(supported)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    for entry in supported:
        name = entry["host"]
        print(f"== {name}: buildx.BuildxBuilders ==")
        print(json.dumps(builders[name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
