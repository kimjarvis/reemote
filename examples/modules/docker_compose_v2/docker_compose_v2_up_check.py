# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Wait for Docker Compose services to become healthy.

The inventory is read from ``inventory.json`` in the current working directory
and validated, then filtered to the ``Ubuntu`` (Docker) hosts this suite
supports; with no such host the example prints a notice and exits 0 rather than
failing. The compose project should already be running on the real SSH hosts.
``docker_compose_v2.up_check`` always yields a wait descriptor; during apply it
polls ``docker compose ps --all --format json`` until the selected services are
running and healthy, or raises ``WaitTimeoutError``. The wait reads no plan-time
facts, so the dry-run plan is deterministic.

The example deploys the project and then waits for its ``web`` and ``worker``
services. Use the same privilege flags for both requests so they inspect the
same Docker identity. ``run`` closes its SSH connections.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_up_check.py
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
    WaitTimeoutError,
    docker_compose_v2,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

SUPPORTED_FAMILIES = ("Ubuntu",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Deploy the demo project, then wait for its core services."""
    yield op(
        docker_compose_v2.compose,
        name="Deploy demo Compose project",
        project_directory="/srv/app",
        project_name="app",
        files=("compose.yaml", "compose.prod.yaml"),
        pull="missing",
        sudo=True,
    )
    yield op(
        docker_compose_v2.up_check,
        name="Wait for demo Compose services",
        project_directory="/srv/app",
        project_name="app",
        files=("compose.yaml", "compose.prod.yaml"),
        services=("web", "worker"),
        require_healthy=True,
        timeout=300,
        interval=5,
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
    except (
        CommandError,
        HostConnectionError,
        PrivilegeError,
        WaitTimeoutError,
    ) as exc:
        print(f"Docker Compose deployment or readiness check failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
