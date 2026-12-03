# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a one-off migration command in a Docker Compose service.

The compose files must already exist under ``/srv/app`` on the real SSH hosts.
``docker_compose_v2.service_exec`` always runs ``docker compose run --rm`` and
creates a disposable container for the selected service. The command is an
explicit argv tuple here, so no shell is introduced inside the container.
``env_vars`` supplies container environment variables; it is separate from the
request-level ``env`` used for Compose interpolation.

The example prints a dry-run plan and then applies the same branch-free deploy.
Use ``sudo=True`` when the inventory user cannot access the Docker daemon.
``run`` closes its SSH connections.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py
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
    """Apply database migrations in a disposable web container."""
    yield op(
        docker_compose_v2.service_exec,
        name="Run demo database migrations",
        project_directory="/srv/app",
        project_name="app",
        files=("compose.yaml", "compose.prod.yaml"),
        service="web",
        command=("python", "manage.py", "migrate", "--noinput"),
        env_vars=(("DJANGO_SETTINGS_MODULE", "app.settings.production"),),
        no_deps=True,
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
        print(f"Docker Compose service command failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
