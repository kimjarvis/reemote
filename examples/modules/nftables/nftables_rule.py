# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure an SSH accept rule is owned by a stable nftables comment.

The deploy creates a dedicated demo table and base chain, then ensures a TCP
port 22 accept rule tagged ``reemote:ssh``. The comment identifies the rule for
idempotent updates and handle-based deletion without matching unrelated rules.
The request is yielded twice; the second is a no-op in apply. The family's own
escalator -- ``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine -- supplies
CAP_NET_ADMIN, and ``when=is_nftables_host`` keeps the rule off the Alpine demo
host, whose kernel cannot load ``nf_tables`` at all. Every request drives
``nft``, so ``main`` awaits ``provision_nftables`` from the sibling
``provision_nftables.py`` before the two phases.

Run it with::

    uv run python examples/modules/nftables/nftables_rule.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, nftables, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import (
    is_nftables_host,
    load_inventory,
    privilege_kwargs,
    run_example,
)
from provision_nftables import provision_nftables


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the demo chain and its owned SSH rule twice."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name="reemote_demo",
        **become,
        when=is_nftables_host,
    )
    yield op(
        nftables.chain,
        name="Ensure input chain",
        chain_name="input",
        table="reemote_demo",
        chain_type="filter",
        hook="input",
        priority="filter",
        policy="accept",
        **become,
        when=is_nftables_host,
    )
    for label in ("Ensure SSH rule", "Ensure SSH rule again"):
        yield op(
            nftables.rule,
            name=label,
            chain="input",
            table="reemote_demo",
            rule="tcp dport 22 accept",
            comment="reemote:ssh",
            **become,
            when=is_nftables_host,
        )


async def main() -> None:
    """Provision nftables, then plan and apply the demo deploy."""
    inventory = load_inventory()
    await run_example(inventory, deploy, provision=provision_nftables)


if __name__ == "__main__":
    asyncio.run(main())
