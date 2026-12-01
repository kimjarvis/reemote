# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather named nftables sets and maps with their current elements.

This read-only example prints ``(family, table, name)`` keyed records, including
the element type, flags, timeout and normalized element list. Maps are included
alongside sets, as proposed by the nftables fact API.

Run it with::

    uv run python examples/modules/nftables/nftables_sets.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import NftablesSets

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import gather


async def main() -> None:
    await gather(NftablesSets)


if __name__ == "__main__":
    asyncio.run(main())
