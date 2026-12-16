# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather nftables chains with their hook, priority, type and policy.

The read-only example prints each ``(family, table, name)`` keyed chain record
as JSON in inventory order. JSON's numeric ``prio`` is also exposed as
``priority``. It first gathers ``NftablesChains`` with no filter and then passes
``family="inet", table="reemote_demo"`` to ``gather_example`` to narrow the
result to one table (an absent table yields an empty projection, not an
error). The read needs CAP_NET_ADMIN, so the fact elevates itself and the
example passes no privilege keyword. All three reemote families (Ubuntu, RedHat
and Alpine) are supported, so every inventory host is managed without a family
guard.

The example assumes nftables is already provisioned on its hosts: run the
standalone ``provision_nftables.py --inventory inventory.json --present True``
first. It does not install the ``nft`` binary itself. It reads the inventory
file named by ``--inventory`` (e.g. ``inventory.json``), validated up front
with ``validate_inventory``. The script makes no host changes, so it takes no
``--check`` switch and has no cleanup pass.

Run it with::

    uv run python examples/modules/nftables/nftables_chains.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import InventoryError, NftablesChains, validate_inventory

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_nftables`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import gather_example
from provision_nftables import inventory_parser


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

    print("\n== All chains ==")
    await gather_example(inventory, NftablesChains)
    print("\n== Chains in inet reemote_demo only ==")
    await gather_example(inventory, NftablesChains, family="inet", table="reemote_demo")


if __name__ == "__main__":
    asyncio.run(main())
