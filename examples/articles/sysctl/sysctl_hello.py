# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two operations against persistent SSH hosts.

Two ``files.install`` requests write a greeting and the host name under
``/tmp`` at mode ``0644``; no family guard is applied because every inventory
family takes part in the sysctl article. It runs through the shared preview-
first ``execute`` with a ``--apply`` opt-in.

Run it with::

    uv run python examples/articles/sysctl/sysctl_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sysctl_article_common import execute, load_inventory, parser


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
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
