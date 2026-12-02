# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create, bootstrap and select a Docker Buildx builder.

The inventory targets two real SSH hosts. Docker and the Buildx plugin must
already be installed and usable by the inventory user. ``buildx.builder`` reads
``BuildxBuilders`` and creates ``multiarch`` only when absent; driver or platform
drift recreates it. ``bootstrap=True`` starts an inactive builder and ``use=True``
selects it only when another builder is active.

The example prints a dry-run plan and then applies one branch-free request.
Rootful Docker normally needs ``sudo=True``; remove that flag for rootless Docker.
``run`` closes the SSH connections it opens.

Run it with::

    uv run python examples/modules/buildx/buildx_builder.py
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
    """Provision the multi-platform builder when it differs from the request."""
    yield op(
        buildx.builder,
        name="Provision multiarch builder",
        builder="multiarch",
        driver="docker-container",
        platforms=("linux/amd64", "linux/arm64"),
        bootstrap=True,
        use=True,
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
