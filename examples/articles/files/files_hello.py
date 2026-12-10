# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical pair on persistent SSH hosts of every family, inside the files lab.

Two ``files.install`` requests write a greeting and the host name into the
login-writable ``USER_DIR``. Because both land in a user-owned tree, neither
request elevates and none carries a family guard, so the same deploy runs
unchanged on Ubuntu, RedHat and Alpine hosts.

Run it with::

    uv run python examples/articles/files/files_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import USER_DIR, execute, load_inventory, parser


def deploy(host):
    # Both writes land in the login-writable tree, so neither needs elevation
    # and no request carries a family guard: the same deploy runs everywhere.
    yield op(files.install, name="Write a greeting",
             content="Hello from reemote!\n", dest=f"{USER_DIR}/hello.txt",
             mode="0644")
    yield op(files.install, name="Record the host name",
             content=f"written on {host.name}\n", dest=f"{USER_DIR}/host.txt",
             mode="0644")


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
