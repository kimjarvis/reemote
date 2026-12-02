# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a dedicated nftables table exists, twice.

The deploy yields ``nftables.table`` for ``inet reemote_demo`` twice. The first
request creates the table when absent; the second is a no-op in apply because
its fresh fact cache sees the first command. No existing table or rule is
flushed. Every mutation is elevated with the family's own escalator -- ``sudo``
on Ubuntu and RedHat, ``doas`` on stock Alpine, which ships no ``sudo`` binary --
and carries ``when=is_nftables_host``, the guard for the families whose demo
kernel loads ``nf_tables``; the Alpine demo host renders as skipped.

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
from nftables_example_common import is_nftables_host, privilege_kwargs, run_example


def deploy(host: Host) -> Generator[OperationRequest]:
    """Yield the same idempotent table request twice."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name="reemote_demo",
        **become,
        when=is_nftables_host,
    )
    yield op(
        nftables.table,
        name="Ensure demo table again",
        table_name="reemote_demo",
        **become,
        when=is_nftables_host,
    )


async def main() -> None:
    await run_example(deploy)


if __name__ == "__main__":
    asyncio.run(main())
