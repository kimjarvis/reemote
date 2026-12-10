# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather active nftables tables, optionally restricted to one family.

This read-only example prints the ``(family, name)`` keyed table records as JSON.
Pass ``family="ip"`` to ``gather`` to inspect only IPv4 tables. The default
``None`` returns every family present in ``nft -j list ruleset``. The read needs
the ``nft`` binary, so ``main`` awaits ``provision_nftables`` from the sibling
``provision_nftables.py`` before gathering; a family the guard skips is never
connected.

Run it with::

    uv run python examples/modules/nftables/nftables_tables.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import NftablesTables

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import gather, load_inventory
from provision_nftables import provision_nftables


async def main() -> None:
    """Provision nftables, then read the live tables."""
    inventory = load_inventory()
    await gather(inventory, NftablesTables, provision=provision_nftables)


if __name__ == "__main__":
    asyncio.run(main())
