# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a dedicated Incus storage pool on the lab hosts.

The pool is created by the ``incus`` CLI, which the daemon's own package supplies
on every inventory family, so the request carries no family guard: the shared
provisioner brings the daemon up first and only the escalation tool differs.

Run it with::

    uv run python examples/articles/incus/incus_pools.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import incus, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import execute, load_inventory, parser, privilege_kwargs

POOL = "fast"
DRIVER = "dir"


def deploy(host):
    become = privilege_kwargs(host.family)
    yield op(
        incus.ensure_storage_pool,
        name="Ensure fast storage pool",
        pool_name=POOL,
        driver=DRIVER,
        **become,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
