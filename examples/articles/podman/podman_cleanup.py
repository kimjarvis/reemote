# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove the article's services and containers; volume deletion is a separate choice.

When a Quadlet generator is present it stops the generated services (gated on
an active user manager) and removes the unit sources, then ``checkpoint``
barriers drop the containers and networks; the two lab volumes are deleted only
under ``--delete-data``. It finally removes the article workspace, every
request guarded ``when=is_ubuntu``.

Run it with::

    uv run python examples/articles/podman/podman_cleanup.py
"""

import asyncio
import sys
from functools import partial
from pathlib import Path

from reemote import Shell, act, checkpoint, fact, files, op, podman, quadlet

sys.path.insert(0, str(Path(__file__).resolve().parent))
from podman_article_common import (
    CONTAINER,
    MANAGER_CHECK,
    NETWORK,
    PREFIX,
    QUADLET_CONTAINER,
    SERVICE,
    VOLUME,
    checked,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from podman_quadlet import QUADLET_NETWORK, QUADLET_VOLUME, SOURCES


def deploy(host, context, *, delete_data=False):
    if not is_ubuntu(host):
        return
    generator = yield fact(
        quadlet.QuadletGeneratorPath, name="Check for a Quadlet installation"
    )
    if generator:
        result = yield act(
            Shell, name="Check the user manager before cleanup", command=MANAGER_CHECK
        )
        checked(result, host.name, "user manager unavailable")
        for unit in (SERVICE, f"{PREFIX}-volume.service", f"{PREFIX}-network.service"):
            yield op(
                quadlet.service,
                name=f"Stop {unit}",
                unit=unit,
                state="stopped",
                user_mode=True,
                enabled=None,
                when=is_ubuntu,
            )
        yield checkpoint(name="Generated services have stopped")
        for filename, _ in SOURCES:
            yield op(
                quadlet.unit,
                name=f"Remove {filename}",
                filename=filename,
                path=context["source"],
                present=False,
                user_mode=True,
                when=is_ubuntu,
            )
    yield checkpoint(name="Systemd no longer owns the containers")
    for container in (CONTAINER, QUADLET_CONTAINER):
        yield op(
            podman.container,
            name=f"Remove {container}",
            container=container,
            present=False,
            when=is_ubuntu,
        )
    yield checkpoint(name="Containers are gone")
    for network in (NETWORK, QUADLET_NETWORK):
        yield op(
            podman.network,
            name=f"Remove {network}",
            network=network,
            present=False,
            when=is_ubuntu,
        )
    if delete_data:
        for volume in (VOLUME, QUADLET_VOLUME):
            yield op(
                podman.volume,
                name=f"Delete {volume}",
                volume=volume,
                present=False,
                when=is_ubuntu,
            )
    yield op(
        files.directory,
        name="Remove the article workspace",
        path=context["lab"],
        present=False,
        when=is_ubuntu,
    )


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument(
        "--delete-data",
        action="store_true",
        help="also irreversibly delete the two lab volumes",
    )
    args = cli.parse_args(argv)
    return await execute(
        load_inventory(args.inventory),
        partial(deploy, delete_data=args.delete_data),
        apply_changes=args.apply,
    )


if __name__ == "__main__":
    asyncio.run(main())
