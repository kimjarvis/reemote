# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical pair on persistent Ubuntu SSH hosts."""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    HELLO_DIR,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(files.install, name="Write a greeting", content="Hello from reemote!\n",
             dest=f"{HELLO_DIR}/hello.txt", mode="0644", when=is_ubuntu)
    yield op(files.install, name="Record the host name", content=f"written on {host.name}\n",
             dest=f"{HELLO_DIR}/host.txt", mode="0644", when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy,
                         apply_changes=args.apply, needs_firewalld=False)


if __name__ == "__main__":
    asyncio.run(main())
