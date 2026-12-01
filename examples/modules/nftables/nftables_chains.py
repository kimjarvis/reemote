# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather nftables chains with their hook, priority, type and policy.

The read-only example prints each ``(family, table, name)`` keyed chain record.
JSON's numeric ``prio`` is also exposed as ``priority``. Pass ``family`` and
``table`` to ``gather`` to narrow the result to one table.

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
from nftables_example_common import gather


async def main() -> None:
    await gather(NftablesChains)


if __name__ == "__main__":
    asyncio.run(main())
