# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical pair of content writes on persistent Ubuntu SSH hosts.

Two ``files.install`` requests write a greeting and the host name into the
reserved lab directory at mode ``0644``, guarded ``when=is_ubuntu``. It is the
article's baseline single-stage deploy, run through the same preview-first
``execute`` the other stages share.

Run it with::

    uv run python examples/articles/uv/uv_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import LAB, execute, is_ubuntu, load_inventory, parser


def deploy(host):
    yield op(files.install, name="Write a greeting",
             content="Hello from reemote!\n", dest=f"{LAB}/hello.txt",
             mode="0644", when=is_ubuntu)
    yield op(files.install, name="Record the host name",
             content=f"written on {host.name}\n", dest=f"{LAB}/host.txt",
             mode="0644", when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), (("hello", deploy),),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
