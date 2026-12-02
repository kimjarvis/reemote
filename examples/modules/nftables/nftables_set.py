# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure an interval set exists with the requested type and flags.

The deploy creates ``inet reemote_demo`` and an ``ipv4_addr`` interval set named
``trusted``. Repeating the set request is a no-op in apply. Changing the set type
or flags recreates only this named set; no whole-ruleset flush is performed.
Every mutation is elevated with the family's own escalator -- ``sudo`` on
Ubuntu and RedHat, ``doas`` on Alpine -- and guarded by
``when=is_nftables_host``, so the demo host whose kernel lacks ``nf_tables`` is
skipped rather than failed.

Run it with::

    uv run python examples/modules/nftables/nftables_set.py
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
    """Ensure the demo table and interval set twice."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name="reemote_demo",
        **become,
        when=is_nftables_host,
    )
    for label in ("Ensure trusted set", "Ensure trusted set again"):
        yield op(
            nftables.set,
            name=label,
            set_name="trusted",
            table="reemote_demo",
            set_type="ipv4_addr",
            flags=("interval",),
            **become,
            when=is_nftables_host,
        )


async def main() -> None:
    await run_example(deploy)


if __name__ == "__main__":
    asyncio.run(main())
