# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Build and load a Docker image with an existing Buildx builder.

The inventory targets two real SSH hosts. The context must already exist under
``/srv/reemote-build`` and the ``multiarch`` builder must already be available.
``buildx.build`` defaults to ``docker buildx build`` and skips when every local
image tag exists; ``load=True`` makes that tag check converge. Use ``push=True``
instead to publish, or no tags to build unconditionally. ``run`` closes the SSH
connections it opens.

Run it with::

    uv run python examples/modules/buildx/buildx_build.py
"""

import asyncio
from collections.abc import Generator

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    buildx,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

INVENTORY = [
    {
        "host": "web1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.101",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
    {
        "host": "web2",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.102",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]


def deploy(host: Host) -> Generator[OperationRequest]:
    """Build and load the tagged image when it is absent locally."""
    yield op(
        buildx.build,
        name="Build demo image",
        path="/srv/reemote-build",
        tags=("localhost/reemote-demo:1.0",),
        build_args=(("VERSION", "1.0"),),
        builder="multiarch",
        platforms=("linux/amd64",),
        cache_from=("type=registry,ref=registry.example.test/reemote-demo:cache",),
        cache_to=("type=registry,ref=registry.example.test/reemote-demo:cache,mode=max",),
        load=True,
        sudo=True,
    )


async def main() -> None:
    try:
        validate_inventory(INVENTORY)
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(INVENTORY, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Buildx deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
