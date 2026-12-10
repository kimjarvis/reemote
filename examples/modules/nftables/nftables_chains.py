# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather nftables chains with their hook, priority, type and policy.

The read-only example prints each ``(family, table, name)`` keyed chain record.
JSON's numeric ``prio`` is also exposed as ``priority``. Pass ``family`` and
``table`` to ``gather`` to narrow the result to one table. The read needs the
``nft`` binary, so ``main`` awaits ``provision_nftables`` from the sibling
``provision_nftables.py`` before gathering; a family the guard skips is never
connected.

Run it with::

    uv run python examples/modules/nftables/nftables_chains.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import NftablesChains

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import gather, load_inventory
from provision_nftables import provision_nftables


async def main() -> None:
    """Provision nftables, then read the live chains."""
    inventory = load_inventory()
    await gather(inventory, NftablesChains, provision=provision_nftables)


if __name__ == "__main__":
    asyncio.run(main())
