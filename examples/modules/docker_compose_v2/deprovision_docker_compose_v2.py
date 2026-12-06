# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision Docker Compose v2 on the demo hosts after the docker_compose_v2 examples have run.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_docker_compose_v2.py``: it reverses exactly the actions that helper
performs, returning a host to the state it had before provisioning. The live
sweep calls it once per host after every script in
``examples/modules/docker_compose_v2/`` has finished; no docker_compose_v2
example imports or awaits it.

Deprovisioning is the reemote equivalent of::

    docker compose --project-directory /srv/app --project-name app down   # while the files exist
    sudo rm -f /srv/app/compose.yaml /srv/app/compose.prod.yaml /srv/app/manage.py
    sudo rmdir /srv/app                    # only when left empty (the uv suite shares it)
    sudo apt-get purge -y docker.io docker-compose-v2
    sudo rm -rf /var/lib/docker            # image storage the packages leave

The ``down`` step runs *first*, while the project files are still on disk, and
is guarded on their existence, so a host that was never seeded sends no daemon
call at all; it stops and removes the containers of exactly the demo project
name, never any other stack. The package deploy yields one
``apt.packages`` request with ``present=False`` and ``purge=True`` (so the
packages' config trees go with the binaries), idempotent on the same
installed-packages fact the installer rode: a host that never carried Docker
plans no change. Purging also stops and disables the socket-activated daemon,
so no separate service step is needed on the way out. The image storage under
``/var/lib/docker`` is not package payload -- Docker creates it on its first
pull -- so one guarded elevated ``Shell`` action removes it last; the ``[ -d ]``
test keeps the step a no-op where the directory was never made. A busy storage
mount can fail the ``rm``; that is reported as a ``CommandError`` naming the
host rather than silently ignored.

The unseed removes only the three files provisioning writes and ``rmdir``s
``/srv/app`` only when it is left empty -- the uv and go examples keep their
own trees inside it, and those survive untouched.

The module is runnable on its own::

    uv run python examples/modules/docker_compose_v2/deprovision_docker_compose_v2.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    apt,
    gather_action,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_docker_compose_v2 import DOCKER_PACKAGES, PROJECT_DIRECTORY

# Bring the demo project down while its files still exist, so no orphaned
# container outlives the teardown. Guarded on the seeded compose.yaml and
# scoped to the demo project name, so nothing else on the host is touched; the
# trailing ``true`` keeps the whole step a no-op when the files never existed.
PROJECT_DOWN_COMMAND = (
    f"sh -c 'if [ -e {PROJECT_DIRECTORY}/compose.yaml ]; then docker compose "
    f"--project-directory {PROJECT_DIRECTORY} --project-name app "
    f"-f {PROJECT_DIRECTORY}/compose.yaml -f {PROJECT_DIRECTORY}/compose.prod.yaml down --remove-orphans; "
    "fi; true'"
)

# The unseed of the three demo files, mirroring the seeding step's privilege:
# elevated, because the seeding wrote root-owned files under the root-owned
# ``/srv``. Only the project directory is rmdir'd, and only when left empty --
# rmdir cannot remove a non-empty directory, so the uv and go trees inside it
# survive untouched.
PROJECT_CLEANUP_COMMAND = (
    f"sh -c 'rm -f {PROJECT_DIRECTORY}/compose.yaml "
    f"{PROJECT_DIRECTORY}/compose.prod.yaml {PROJECT_DIRECTORY}/manage.py; "
    f"rmdir {PROJECT_DIRECTORY} /srv 2>/dev/null; true'"
)

# The image storage Docker creates on its first pull; not package payload, so
# package removal leaves it behind. The cleanup test guards on its existence.
STORAGE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/docker ]; then rm -rf /var/lib/docker; fi'"
)


def remove_docker_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the Docker engine and Compose plugin with ``apt.packages``.

    One branch-free request, ``present=False`` and ``purge=True`` so the config
    trees go with the binaries; idempotent on ``AptPackages``. Elevated: the
    dpkg database is root-owned, and purging is what stops the daemon.
    """
    yield op(
        apt.packages,
        name="Remove Docker Engine and the Compose plugin",
        packages=DOCKER_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    Every step is elevated, mirroring the seeding: the ``down`` and the unseed
    touch root-owned state under ``/srv``, and the storage cleanup removes
    ``/var/lib/docker``. Each command carries its own ``sh -c`` so the whole
    compound body lands inside one escalation.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def deprovision_docker_compose_v2(inventory: list[dict[str, Any]]) -> None:
    """Take the demo project down, then remove Docker and its seeded state.

    The mirror of ``provision_docker_compose_v2.provision_docker_compose_v2``:
    Ubuntu entries only -- every other family is left alone -- project ``down``
    first, then the unseed, the package purge and the storage cleanup. Same
    error contract: unreachable hosts and rejected escalations raise
    ``HostConnectionError`` / ``PrivilegeError``, a failing transaction or
    shell raises ``CommandError`` naming the host.
    """
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        return
    await _run_shell(entries, PROJECT_DOWN_COMMAND)
    await _run_shell(entries, PROJECT_CLEANUP_COMMAND)
    await run(entries, remove_docker_apt)
    await _run_shell(entries, STORAGE_CLEANUP_COMMAND)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [entry["host"] for entry in inventory if entry.get("family") == "Ubuntu"]
    if not hosts:
        print("\n== No host in the 'Ubuntu' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning docker_compose_v2 on: {', '.join(hosts)} ==")
    try:
        await deprovision_docker_compose_v2(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Docker removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
