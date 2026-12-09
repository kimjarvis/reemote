# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Repeat the canonical writes on persistent Ubuntu SSH hosts.

The baseline trio creates the article workspace at mode ``0700`` then two
``files.install`` requests write a greeting and the host name at mode ``0600``
under it, all ``when=is_ubuntu``. It calls ``execute`` with
``needs_podman=False`` because it runs no Podman command, so rootless preflight
does not demand the engine first.

Run it with::

    uv run python examples/articles/podman/podman_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from podman_article_common import execute, is_ubuntu, load_inventory, parser


def deploy(host, context):
    yield op(
        files.directory,
        name="Create the article workspace",
        path=context["lab"],
        mode="0700",
        when=is_ubuntu,
    )
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest=f"{context['lab']}/hello.txt",
        mode="0600",
        when=is_ubuntu,
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest=f"{context['lab']}/host.txt",
        mode="0600",
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(
        load_inventory(args.inventory),
        deploy,
        apply_changes=args.apply,
        needs_podman=False,
    )


if __name__ == "__main__":
    asyncio.run(main())
