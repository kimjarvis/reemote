# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two operations against persistent Ubuntu SSH hosts.

The article's baseline pair of ``files.install`` requests writes a greeting and
the host name under ``/tmp``, each guarded ``when=is_ubuntu``. It runs through
the shared ``execute``, which previews the plan and applies only on
``--apply``, giving the netplan section the same visible starting point as the
other articles.

Run it with::

    uv run python examples/articles/netplan/netplan_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from netplan_article_common import execute, is_ubuntu, load_inventory, parser


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
        when=is_ubuntu,
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
