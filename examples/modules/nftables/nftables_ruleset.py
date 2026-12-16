# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the complete normalized nftables ruleset from each inventory host.

The read-only example runs ``nft -j list ruleset`` through ``gather_example``
and prints tables, chains, sets, maps and rules as JSON in inventory order.
Tuple keys are rendered as strings for JSON. Reading firewall state needs
CAP_NET_ADMIN; the fact elevates itself -- a passwordless sudo probe followed by
the inventory-selected privileged transport -- so no privilege keyword is passed
by the example. Every inventory host is managed because all three reemote
families (Ubuntu, RedHat and Alpine) are supported, and there is no family
guard.

The example assumes nftables is already provisioned on its hosts: run the
standalone ``provision_nftables.py --inventory inventory.json --present True``
first. It does not install the ``nft`` binary itself. It reads the inventory
file named by ``--inventory`` (e.g. ``inventory.json``), validated up front
with ``validate_inventory``. The script makes no host changes, so it takes no
``--check`` switch and has no cleanup pass.

Run it with::

    uv run python examples/modules/nftables/nftables_ruleset.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import InventoryError, NftablesRuleset, validate_inventory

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

    await gather_example(inventory, NftablesRuleset)


if __name__ == "__main__":
    asyncio.run(main())
