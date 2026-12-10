# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two operations against persistent SSH hosts.

The two requests write into ``/tmp`` and run no Incus command, so this script
needs no daemon and provisions nothing: it runs on every inventory family
exactly as written, and ``privilege_kwargs`` never enters its deploy.

Run it with::

    uv run python examples/articles/incus/incus_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import execute, load_inventory, parser


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    inventory = load_inventory(args.inventory)
    await execute(inventory, deploy, apply_changes=args.apply, provision=False)


if __name__ == "__main__":
    asyncio.run(main())
