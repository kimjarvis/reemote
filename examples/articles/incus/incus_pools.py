# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a dedicated Incus storage pool on the lab hosts."""

import asyncio
import sys
from pathlib import Path

from reemote import incus, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import execute, is_ubuntu, load_inventory, parser

POOL = "fast"
DRIVER = "dir"


def deploy(host):
    yield op(
        incus.ensure_storage_pool,
        name="Ensure fast storage pool",
        pool_name=POOL,
        driver=DRIVER,
        sudo=True,
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
