# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Validate and atomically load a complete inline nftables ruleset.

``nftables.ruleset`` first yields ``nft -c -f -`` and then ``nft -f -``. The
default ``flush=False`` adds the declared demo table without replacing tables,
chains or rules managed by Docker, Podman, libvirt or fail2ban. This operation is
intentionally non-idempotent: every request validates and loads the ruleset.
The mutation is elevated with the family's own escalator -- ``sudo`` on Ubuntu
and RedHat, ``doas`` on Alpine -- and guarded by ``when=is_nftables_host``, so
the demo host whose kernel cannot open the Netlink socket is skipped. The
request drives ``nft``, so ``main`` awaits ``provision_nftables`` from the
sibling ``provision_nftables.py`` before the two phases.

Run it with::

    uv run python examples/modules/nftables/nftables_ruleset_apply.py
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

RULESET = """
table inet reemote_demo {
    chain input {
        type filter hook input priority filter; policy accept;
    }
}
"""


def deploy(host: Host) -> Generator[OperationRequest]:
    """Validate and load the demo ruleset without flushing other state."""
    yield op(
        nftables.ruleset,
        name="Validate and load demo ruleset",
        ruleset=RULESET,
        flush=False,
        validate=True,
        **privilege_kwargs(host.family),
        when=is_nftables_host,
    )


async def main() -> None:
    """Provision nftables, then plan and apply the demo deploy."""
    inventory = load_inventory()
    await run_example(inventory, deploy, provision=provision_nftables)


if __name__ == "__main__":
    asyncio.run(main())
