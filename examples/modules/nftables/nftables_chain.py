# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create a base chain and reconcile its policy without dropping its rules.

The deploy ensures ``inet reemote_demo`` exists, then creates an ``input`` base
chain with the standard filter hook. A policy-only difference is applied with
``nft chain ... '{ policy ...; }'`` rather than deleting the chain, so unrelated
rules survive. The chain request is yielded twice to demonstrate apply-phase
idempotence. All mutations are elevated with the family's own escalator --
``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine -- and guarded by
``when=is_nftables_host``, so the Alpine demo host renders as skipped. Every
request drives ``nft``, so ``main`` awaits ``provision_nftables`` from the
sibling ``provision_nftables.py`` before the two phases.

Run it with::

    uv run python examples/modules/nftables/nftables_chain.py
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
    """Ensure the demo table and its base chain."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name="reemote_demo",
        **become,
        when=is_nftables_host,
    )
    for label in ("Ensure input chain", "Ensure input chain again"):
        yield op(
            nftables.chain,
            name=label,
            chain_name="input",
            table="reemote_demo",
            chain_type="filter",
            hook="input",
            priority="filter",
            policy="accept",
            **become,
            when=is_nftables_host,
        )


async def main() -> None:
    """Provision nftables, then plan and apply the demo deploy."""
    inventory = load_inventory()
    await run_example(inventory, deploy, provision=provision_nftables)


if __name__ == "__main__":
    asyncio.run(main())
