# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a private Incus bridge network on the lab hosts."""

import asyncio
import sys
from pathlib import Path

from reemote import incus, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import execute, is_ubuntu, load_inventory, parser

NETWORK = "labbr0"
CONFIG = (
    ("ipv4.address", "10.130.0.1/24"),
    ("ipv4.nat", "true"),
    ("ipv6.address", "none"),
)


def deploy(host):
    yield op(
        incus.ensure_network,
        name="Ensure lab bridge",
        network_name=NETWORK,
        config=CONFIG,
        sudo=True,
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
