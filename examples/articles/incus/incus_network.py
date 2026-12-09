# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a private Incus bridge network on the lab hosts.

A managed bridge is created by the ``incus`` CLI rather than by a distribution
networking tool, so the request is family-neutral and carries no guard; the
provisioner has brought the daemon up on whichever family the host belongs to.

Run it with::

    uv run python examples/articles/incus/incus_network.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import incus, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import execute, load_inventory, parser, privilege_kwargs

NETWORK = "labbr0"
CONFIG = (
    ("ipv4.address", "10.130.0.1/24"),
    ("ipv4.nat", "true"),
    ("ipv6.address", "none"),
)


def deploy(host):
    become = privilege_kwargs(host.family)
    yield op(
        incus.ensure_network,
        name="Ensure lab bridge",
        network_name=NETWORK,
        config=CONFIG,
        **become,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
