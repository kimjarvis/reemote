# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy a Docker Compose project from target-side files.

The module-level inventory targets two real SSH hosts. The compose files must
already exist under ``/srv/app`` on each host. ``docker_compose_v2.compose`` is
stateless and always invokes ``docker compose up -d``; Compose itself skips
services whose definitions have not changed. Set ``present=False`` to run
``down`` instead, optionally with ``remove_volumes=True``.

The example prints a dry-run plan and then applies the same branch-free deploy.
Use ``sudo=True`` when the inventory user cannot access the Docker daemon.
``run`` closes its SSH connections.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_compose.py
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
    docker_compose_v2,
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
    """Bring the demo Compose project up in detached mode."""
    yield op(
        docker_compose_v2.compose,
        name="Deploy demo Compose project",
        project_directory="/srv/app",
        project_name="app",
        files=("compose.yaml", "compose.prod.yaml"),
        pull="missing",
        remove_orphans=True,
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
        print(f"Docker Compose deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
