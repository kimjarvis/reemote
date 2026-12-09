# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Open a runtime-only lab port, or remove it explicitly with --remove."""

import asyncio
import sys
from pathlib import Path

from reemote import firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    TEMP_PORT,
    ZONES,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from firewalld_install import provision


def build_deploy(*, present=True):
    def deploy(host):
        yield op(firewalld.port, name="Manage the temporary listener", zone=ZONES[0],
                 port=TEMP_PORT, present=present, permanent=False, sudo=True, when=is_ubuntu)
    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--remove", action="store_true", help="withdraw the runtime opening")
    args = cli.parse_args(argv)
    return await execute(load_inventory(args.inventory), build_deploy(present=not args.remove),
                         apply_changes=args.apply, provision=provision, required_zones=ZONES)


if __name__ == "__main__":
    asyncio.run(main())
