# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Validate and atomically load a complete inline nftables ruleset.

``nftables.ruleset`` first yields ``nft -c -f -`` and then ``nft -f -``. The
default ``flush=False`` adds the declared demo table without replacing tables,
chains or rules managed by Docker, Podman, libvirt or fail2ban. This operation is
intentionally non-idempotent: every request validates and loads the ruleset.
The mutation needs ``sudo``.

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
from nftables_example_common import run_example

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
        sudo=True,
    )


async def main() -> None:
    await run_example(deploy)


if __name__ == "__main__":
    asyncio.run(main())
