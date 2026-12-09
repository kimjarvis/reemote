# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add source-limited database access, local port forwarding and an ICMP block."""

import asyncio
import sys
from pathlib import Path

from reemote import firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    RICH_RULE,
    ZONES,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from firewalld_install import provision


def deploy(host):
    yield op(firewalld.rich_rule, name="Allow the database client", zone=ZONES[0],
             rule=RICH_RULE, sudo=True, when=is_ubuntu)
    yield op(firewalld.forward_port, name="Redirect the lab listener", zone=ZONES[0],
             port="18081", protocol="tcp", to_port="8080", to_addr="",
             sudo=True, when=is_ubuntu)
    yield op(firewalld.icmp_block, name="Block echo requests in testing",
             zone=ZONES[1], icmp_type="echo-request", sudo=True, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy,
                         apply_changes=args.apply, provision=provision, required_zones=ZONES)


if __name__ == "__main__":
    asyncio.run(main())
