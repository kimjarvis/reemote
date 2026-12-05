# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy a Docker Compose project from target-side files.

The inventory is read from ``inventory.json`` in the current working directory
and validated, then filtered to the ``Ubuntu`` (Docker) hosts this suite
supports; with no such host the example prints a notice and exits 0 rather than
failing. The compose files must already exist under ``/srv/app`` on each host.
``docker_compose_v2.compose`` is stateless and always invokes
``docker compose up -d``; Compose itself skips
services whose definitions have not changed. Set ``present=False`` to run
``down`` instead, optionally with ``remove_volumes=True``.

The example prints a dry-run plan and then applies the same branch-free deploy.
Use ``sudo=True`` when the inventory user cannot access the Docker daemon.
``run`` closes its SSH connections.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_compose.py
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
        print(f"Docker Compose deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
