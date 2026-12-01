# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather nftables rules with handles, expressions, comments and counters.

The read-only example prints the raw normalized rule records as JSON. Pass
``family``, ``table`` or ``chain`` to ``gather`` to restrict the listing.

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
from nftables_example_common import gather


async def main() -> None:
    await gather(NftablesRules)


if __name__ == "__main__":
    asyncio.run(main())
