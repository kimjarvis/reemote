# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Wait for Docker Compose services to become healthy.

The inventory is read from ``inventory.json`` in the current working directory
and validated, then filtered to the ``Ubuntu`` and ``RedHat`` (Docker) hosts
this suite supports; with no such host the example prints a notice and exits 0
rather than failing. Provisioning seeds the project files on the real SSH hosts.
``docker_compose_v2.up_check`` always yields a wait descriptor; during apply it
polls ``docker compose ps --all --format json`` until the selected services are
running and healthy, or raises ``WaitTimeoutError``. The wait reads no plan-time
facts, so the dry-run plan is deterministic.

The example deploys the project and then waits for its ``web`` and ``worker``
services. Use the same privilege flags for both requests so they inspect the
same Docker identity. ``run`` closes its SSH connections.

The demo hosts may ship no Docker at all, so the script first awaits
``provision_docker_compose_v2`` from the sibling
``provision_docker_compose_v2.py`` -- which installs the family's Docker
engine and Compose plugin (the Ubuntu archive pair, or the vendor CE set over
its own dnf channel on RedHat) and seeds the demo ``/srv/app`` project --
before running its own example. A host whose kernel fails the provisioner's
capability probe is named with a skip line and then left alone.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_up_check.py
"""

import asyncio
import json
import sys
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

# The provisioning helper sits in this directory; make sure it is on
# sys.path so ``import provision_docker_compose_v2`` resolves whether the
# example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_docker_compose_v2 import drop_blocked, provision_docker_compose_v2

SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")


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
            print("== No Ubuntu/RedHat host in the inventory; nothing to deploy ==")
            return
        # Install Docker and seed the demo project on every supported host
        # first, so the example runs against a real daemon instead of
        # exiting 127 (see provision_docker_compose_v2.py).
        print("\n== Provisioning docker_compose_v2 (provision_docker_compose_v2.py) ==")
        blocked = await provision_docker_compose_v2(inventory)
        inventory = drop_blocked(inventory, blocked)
        if not inventory:
            print("== No host left after the capability skips; nothing to deploy ==")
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
