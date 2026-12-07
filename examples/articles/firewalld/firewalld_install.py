# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and enable firewalld on a console-accessible Ubuntu lab host."""

import asyncio
import sys
from pathlib import Path

from reemote import apt, checkpoint, op, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import execute, is_ubuntu, load_inventory, parser


def deploy(host):
    if not is_ubuntu(host):
        return
    yield op(apt.packages, name="Install firewalld", packages=("firewalld",),
             sudo=True, when=is_ubuntu)
    yield checkpoint("Package installed; service is now available")
    yield op(systemd.service, name="Start and enable firewalld", service="firewalld",
             running=True, enabled=True, sudo=True, when=is_ubuntu)


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--allow-firewall-start", action="store_true",
                     help="acknowledge that installation may activate the firewall")
    args = cli.parse_args(argv)
    if args.apply and not args.allow_firewall_start:
        cli.error("--apply requires --allow-firewall-start and out-of-band access")
    return await execute(load_inventory(args.inventory), deploy,
                         apply_changes=args.apply, needs_firewalld=False)


if __name__ == "__main__":
    asyncio.run(main())
