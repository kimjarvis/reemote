# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather nftables rules with handles, expressions, comments and counters.

The read-only example prints the raw normalized rule records as JSON. Pass
``family``, ``table`` or ``chain`` to ``gather`` to restrict the listing. The
read needs the ``nft`` binary, so ``main`` awaits ``provision_nftables`` from the
sibling ``provision_nftables.py`` before gathering; a family the guard skips is
never connected.

Run it with::

    uv run python examples/modules/nftables/nftables_rules.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import NftablesRules

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import gather, load_inventory
from provision_nftables import provision_nftables


async def main() -> None:
    """Provision nftables, then read the live rules."""
    inventory = load_inventory()
    await gather(inventory, NftablesRules, provision=provision_nftables)


if __name__ == "__main__":
    asyncio.run(main())
