# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the complete normalized nftables ruleset from each inventory host.

The read-only example runs ``nft -j list ruleset`` through ``gather_fact`` and
prints tables, chains, sets, maps and rules as JSON. Tuple keys are rendered as
strings for JSON. Reading firewall state needs CAP_NET_ADMIN; the fact retries
with passwordless sudo and then the inventory-selected privileged transport.

Run it with::

    uv run python examples/modules/nftables/nftables_ruleset.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import NftablesRuleset

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import gather


async def main() -> None:
    await gather(NftablesRuleset)


if __name__ == "__main__":
    asyncio.run(main())
