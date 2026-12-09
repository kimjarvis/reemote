# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a rootless nginx container, publishing only on host loopback.

It reuses ``podman_resources`` to cache the image, network and volume, a
``checkpoint`` gates them, then one ``podman.container`` request runs nginx
bound to a loopback-only host port on the lab network with the data volume
mounted and ``start=True``. Nothing is published on a routable interface, and
all requests are ``when=is_ubuntu``.

Run it with::

    uv run python examples/articles/podman/podman_container.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, op, podman

sys.path.insert(0, str(Path(__file__).resolve().parent))
from podman_article_common import (
    BASE_IMAGE,
    CONTAINER,
    NETWORK,
    VOLUME,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from podman_resources import deploy as resources


def deploy(host, context):
    yield from resources(host, context)
    yield checkpoint(name="Image, network and volume are ready")
    yield op(
        podman.container,
        name="Run the rootless web container",
        container=CONTAINER,
        image=BASE_IMAGE,
        ports=("127.0.0.1:18080:80",),
        networks=(NETWORK,),
        volumes=(f"{VOLUME}:/usr/share/nginx/html",),
        env_vars=("TZ=UTC",),
        start=True,
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(
        load_inventory(args.inventory), deploy, apply_changes=args.apply
    )


if __name__ == "__main__":
    asyncio.run(main())
