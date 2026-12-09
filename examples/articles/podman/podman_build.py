# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Build a tiny site with a tag derived from every staged build input.

The deploy makes a ``0700`` build directory, ``files.install``-s the
Containerfile and page, a ``checkpoint`` ensures they land before the build,
then ``podman.build`` tags the image with a name embedding a hash of every
input, so identical inputs yield one stable, idempotent tag. Everything is
guarded ``when=is_ubuntu`` and runs rootless in the login user's workspace.

Run it with::

    uv run python examples/articles/podman/podman_build.py
"""

import asyncio
import hashlib
import sys
from pathlib import Path

from reemote import checkpoint, files, op, podman

sys.path.insert(0, str(Path(__file__).resolve().parent))
from podman_article_common import (
    BASE_IMAGE,
    PREFIX,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)

PAGE = "<!doctype html><title>Reemote</title><h1>Rootless with Reemote</h1>\n"
CONTAINERFILE = f"FROM {BASE_IMAGE}\nCOPY index.html /usr/share/nginx/html/index.html\n"
INPUTS = (("Containerfile", CONTAINERFILE), ("index.html", PAGE))
BUILD_ID = hashlib.sha256(repr(INPUTS).encode()).hexdigest()[:16]
BUILT_IMAGE = f"localhost/{PREFIX}:{BUILD_ID}"


def deploy(host, context):
    path = f"{context['lab']}/build"
    yield op(
        files.directory,
        name="Create the build context",
        path=path,
        mode="0700",
        when=is_ubuntu,
    )
    for filename, content in INPUTS:
        yield op(
            files.install,
            name=f"Stage {filename}",
            content=content,
            dest=f"{path}/{filename}",
            mode="0644",
            when=is_ubuntu,
        )
    yield checkpoint(name="Build inputs are on the target")
    yield op(
        podman.build,
        name="Build the versioned site image",
        path=path,
        tags=(BUILT_IMAGE,),
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(
        load_inventory(args.inventory), deploy, apply_changes=args.apply
    )


if __name__ == "__main__":
    asyncio.run(main())
