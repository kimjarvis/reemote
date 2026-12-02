# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reconcile the members of an nftables interval set.

The deploy ensures the demo table and ``trusted`` set exist, then adds two RFC
5737 documentation ranges. ``exclusive=True`` removes members not in the tuple,
so the set converges exactly without replacing its definition. Tuple arguments
keep requests hashable. Every mutation is elevated with the family's own
escalator -- ``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine -- and guarded by
``when=is_nftables_host``, so the demo host without ``nf_tables`` in its kernel
is skipped instead of failing.

Run it with::

    uv run python examples/modules/nftables/nftables_set_elements.py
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
    """Ensure the set and reconcile its elements twice."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name="reemote_demo",
        **become,
        when=is_nftables_host,
    )
    yield op(
        nftables.set,
        name="Ensure trusted set",
        set_name="trusted",
        table="reemote_demo",
        set_type="ipv4_addr",
        flags=("interval",),
        **become,
        when=is_nftables_host,
    )
    for label in ("Reconcile trusted members", "Reconcile trusted members again"):
        yield op(
            nftables.set_elements,
            name=label,
            set_name="trusted",
            table="reemote_demo",
            elements=("10.0.0.0/8", "192.0.2.0/24"),
            exclusive=True,
            **become,
            when=is_nftables_host,
        )


async def main() -> None:
    await run_example(deploy)


if __name__ == "__main__":
    asyncio.run(main())
