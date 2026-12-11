# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a one-off migration command in a Docker Compose service.

The inventory is read from ``inventory.json`` in the current working directory
and validated, then filtered to the ``Ubuntu`` and ``RedHat`` (Docker) hosts
this suite supports; with no such host the example prints a notice and exits 0
rather than failing. A demo Compose project is seeded under ``/srv/app``
by provisioning.
``docker_compose_v2.service_exec`` always runs ``docker compose run --rm`` and
creates a disposable container for the selected service. The command is an
explicit argv tuple here, so no shell is introduced inside the container.
``env_vars`` supplies container environment variables; it is separate from the
request-level ``env`` used for Compose interpolation.

``workdir`` is spelled out rather than trusted to the image. The demo project
mounts the migration stub at ``/app/manage.py``, but ``python:3.12-alpine``
starts in ``/``, so a one-off command issued without it looks for
``/manage.py`` and the container exits 2 with ``can't open file``. Naming the
service's working directory makes the command independent of whichever base
image the project happens to carry.

The example prints a dry-run plan and then applies the same branch-free deploy.
Use ``sudo=True`` when the inventory user cannot access the Docker daemon.
``run`` closes its SSH connections.

The demo hosts may ship no Docker at all, so the script first awaits
``provision_docker_compose_v2`` from the sibling
``provision_docker_compose_v2.py`` -- which installs the family's Docker
engine and Compose plugin (the Ubuntu archive pair, or the vendor CE set over
its own dnf channel on RedHat) and seeds the demo ``/srv/app`` project --
before running its own example. A host whose kernel fails the provisioner's
capability probe is named with a skip line and then left alone.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py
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
    """Apply database migrations in a disposable web container."""
    yield op(
        docker_compose_v2.service_exec,
        name="Run demo database migrations",
        project_directory="/srv/app",
        project_name="app",
        files=("compose.yaml", "compose.prod.yaml"),
        service="web",
        command=("python", "manage.py", "migrate", "--noinput"),
        workdir="/app",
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Docker Compose service command failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
