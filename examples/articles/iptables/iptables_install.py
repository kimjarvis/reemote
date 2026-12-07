# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the Ubuntu userspace tools without enabling a firewall service."""

import asyncio
import sys
from pathlib import Path

from reemote import apt, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import execute, is_ubuntu, load_inventory, parser


def deploy(host):
    yield op(apt.packages, name="Install iptables and kernel inspection tools",
             packages=("iptables", "kmod", "procps"), sudo=True, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply,
                         needs_iptables=False)


if __name__ == "__main__":
    asyncio.run(main())
