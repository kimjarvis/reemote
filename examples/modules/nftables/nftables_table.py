# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a dedicated nftables table exists, twice.

The deploy yields ``nftables.table`` for ``inet reemote_demo`` twice. The first
request creates the table when absent; the second is a no-op in apply because
its fresh fact cache sees the first command. No existing table or rule is
flushed. Every mutation is elevated with ``sudo`` because it needs CAP_NET_ADMIN.

Run it with::

    uv run python examples/modules/nftables/nftables_table.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, nftables, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import run_example


def deploy(host: Host) -> Generator[OperationRequest]:
    """Yield the same idempotent table request twice."""
    yield op(nftables.table, name="Ensure demo table", table_name="reemote_demo", sudo=True)
    yield op(nftables.table, name="Ensure demo table again", table_name="reemote_demo", sudo=True)


async def main() -> None:
    await run_example(deploy)


if __name__ == "__main__":
    asyncio.run(main())
