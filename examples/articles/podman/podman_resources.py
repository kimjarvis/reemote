# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Cache an image and create an article-owned network and persistent volume.

Three ``podman`` requests cache the tagged nginx image and create the lab
network and volume, each labelled with the article prefix, all
``when=is_ubuntu``. The container and Quadlet rows import this deploy so the
image, network and volume exist before anything runs against them.

Run it with::

    uv run python examples/articles/podman/podman_resources.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, podman

sys.path.insert(0, str(Path(__file__).resolve().parent))
from podman_article_common import (
    BASE_IMAGE,
    NETWORK,
    PREFIX,
    VOLUME,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host, context):
    yield op(
        podman.image,
        name="Cache the tagged nginx image",
        image=BASE_IMAGE,
        when=is_ubuntu,
    )
    yield op(
        podman.network,
        name="Create the application network",
        network=NETWORK,
        labels=(f"purpose={PREFIX}",),
        when=is_ubuntu,
    )
    yield op(
        podman.volume,
        name="Create persistent application data",
        volume=VOLUME,
        labels=(f"purpose={PREFIX}",),
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(
        load_inventory(args.inventory), deploy, apply_changes=args.apply
    )


if __name__ == "__main__":
    asyncio.run(main())
