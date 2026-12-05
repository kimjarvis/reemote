# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a one-off migration command in a Docker Compose service.

The inventory is read from ``inventory.json`` in the current working directory
and validated, then filtered to the ``Ubuntu`` (Docker) hosts this suite
supports; with no such host the example prints a notice and exits 0 rather than
failing. The compose files must already exist under ``/srv/app`` on the real
SSH hosts.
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
import json
from collections.abc import Generator
from pathlib import Path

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

SUPPORTED_FAMILIES = ("Ubuntu",)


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
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        inventory = [e for e in inventory if e.get("family") in SUPPORTED_FAMILIES]
        if not inventory:
            print("== No Ubuntu host in the inventory; nothing to deploy ==")
            return
        plans, report, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Docker Compose service command failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
