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
    sudo systemctl stop docker.service docker.socket
    sudo apt-get purge -y docker.io docker-compose-v2          # Ubuntu
    sudo dnf -y remove docker-ce docker-ce-cli containerd.io docker-compose-plugin
    sudo rm -f /etc/yum.repos.d/reemote-docker-ce.repo        # RedHat
    sudo rm -rf /var/lib/docker            # image storage the packages leave
    sudo systemctl daemon-reload && sudo systemctl reset-failed docker.service docker.socket

The teardown mirrors :func:`provision_docker_compose_v2.provision_docker_compose_v2`
family by family: the two shell steps run over every supported host at once, and
the package step is looked up per family in :data:`DEPROVISIONERS`, keyed exactly
like the provisioner's table. ``"Alpine"`` appears in neither, so an Alpine entry
is never connected here either.

The ``down`` step runs *first*, while the project files are still on disk, and is
guarded on their existence *and* on the ``docker`` binary being present, so a host
the capability probe blocked -- provisioned with nothing, and with a
``compose.yaml`` this script never wrote -- sends no daemon call and does not exit
127. Where it does run it stops and removes the containers of exactly the demo
project name, never any other stack. The package deploys are the installer's own
operations reversed: ``apt.packages`` with ``present=False`` and ``purge=True`` (so
the packages' config trees go with the binaries), and ``dnf.packages`` with
``present=False`` followed by ``dnf.repo(present=False)``, which deletes this
example's own ``reemote-docker-ce.repo`` and leaves the vendor's multi-section
``docker-ce.repo`` alone. Both are idempotent on the same installed-packages
fact the installer rode: a host that never carried Docker plans no change.
Removing the packages stops and disables the daemon on both families -- dpkg
purges the socket-activated units, and the CE rpm's own scriptlet does it on the
way out -- but neither one *releases* them: dockerd is socket-activated, so the
teardown takes ``docker.socket`` down itself before the package step (see
:data:`SOCKET_QUIESCE_COMMAND`) and clears any failed state afterwards (see
:data:`UNIT_STATE_RESET_COMMAND`). The image storage under
``/var/lib/docker`` is not package payload -- Docker creates it
on its first pull, and on Enterprise Linux it is a *different* tree from podman's
``/var/lib/containers`` -- so one guarded elevated ``Shell`` action removes it last;
the ``[ -d ]`` test keeps the step a no-op where the directory was never made. A
busy storage mount can fail the ``rm``; that is reported as a ``CommandError``
naming the host rather than silently ignored.

The unseed removes only the three files provisioning writes and ``rmdir``s
``/srv/app`` only when it is left empty -- the uv and go examples keep their
own trees inside it, and those survive untouched.

The module is runnable on its own::

    uv run python examples/modules/docker_compose_v2/deprovision_docker_compose_v2.py
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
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
    dnf,
    gather_action,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_docker_compose_v2 import (
    DNF_REPO_ID,
    PROJECT_DIRECTORY,
    REDHAT_DOCKER_PACKAGES,
    UBUNTU_DOCKER_PACKAGES,
)

# Bring the demo project down while its files still exist, so no orphaned
# container outlives the teardown. Guarded on the seeded compose.yaml, on the
# ``docker`` binary and scoped to the demo project name, so a host that was
# never provisioned -- or was set aside by the provisioner's kernel capability
# probe -- sends no daemon call at all instead of exiting 127; nothing else on
# the host is touched. The trailing ``true`` keeps the whole step a no-op when
# the guard fails.
PROJECT_DOWN_COMMAND = (
    f"sh -c 'if [ -e {PROJECT_DIRECTORY}/compose.yaml ] "
    "&& command -v docker >/dev/null 2>&1; then docker compose "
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

# Take both socket-activated units down *before* the packages go (issue #135
# problem 17). Dockerd is socket-activated, and removing the package while
# ``docker.socket`` is still the running unit is what leaves systemd reporting
# "Socket unit configuration has changed while unit has been running, no open
# socket file descriptor left": the unit stays live but non-functional, then
# burns its start limit, so every later ``systemctl start docker.service`` on
# the host fails with "Unit docker.socket failed to load properly" -- a
# teardown residue that reads as an OS fault two hundred scripts later. The
# package scriptlets stop and disable the daemon but do not release the socket
# unit, so this step owns it. Both names are stopped together (ordering is
# systemd's: stopping the socket takes the dependent service with it), and the
# guards keep a host that never carried Docker a no-op instead of an error.
SOCKET_QUIESCE_COMMAND = (
    "sh -c 'systemctl stop docker.service docker.socket 2>/dev/null; true'"
)

# The last step, and the other half of the same rule: a transaction that did
# leave either unit ``failed`` (an aborted install, a kill mid-``up``) has to be
# handed back clean, because ``reset-failed`` is the only verb that clears the
# start-limit counter a ``failed`` unit keeps. ``daemon-reload`` first so
# systemd forgets the purged unit files, and both are guarded for the same
# reason as the step above: on a host with no docker at all there is nothing to
# reset, and that is success, not failure.
UNIT_STATE_RESET_COMMAND = (
    "sh -c 'systemctl daemon-reload 2>/dev/null; "
    "systemctl reset-failed docker.service docker.socket 2>/dev/null; true'"
)


def remove_docker_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the Docker engine and Compose plugin with ``apt.packages``.

    One branch-free request, ``present=False`` and ``purge=True`` so the config
    trees go with the binaries; idempotent on ``AptPackages``. Elevated: the
    dpkg database is root-owned, and purging is what stops the daemon.
    """
    yield op(
        apt.packages,
        name="Remove Docker Engine and the Compose plugin",
        packages=UBUNTU_DOCKER_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_docker_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the CE packages, then the repo file ``dnf.repo`` wrote.

    The mirror of the installer's first two requests, in install order: the four
    package names are dropped from the rpm database (the CE scriptlets stop the
    daemon on the way out, so no service request is needed), then
    ``dnf.repo(present=False)`` deletes the single ``reemote-docker-ce.repo``
    file the installer wrote -- the example's own channel id, not the vendor's
    ``docker-ce-stable``, so a host that also carries the docker role's
    ``docker-ce.repo`` loses only this channel and keeps that one -- and is
    idempotent on ``DnfRepoFile``, so a host that never got the channel removes
    nothing. Leaving the file behind would poison every later transaction on a
    shared host the way a stale third-party channel already does, which is the
    whole reason the teardown owns it. Both are elevated.
    """
    yield op(
        dnf.packages,
        name="Remove Docker Engine and the Compose plugin",
        packages=REDHAT_DOCKER_PACKAGES,
        present=False,
        sudo=True,
    )
    yield op(
        dnf.repo,
        name="Remove the Docker CE repository",
        src=DNF_REPO_ID,
        present=False,
        sudo=True,
    )


# Family teardown deploys, keyed like the provisioner's table -- and, like it,
# with no ``"Alpine"`` entry, so that family is never contacted on the way out
# either.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_docker_apt,
    "RedHat": remove_docker_dnf,
}


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    Every step is elevated, mirroring the seeding: the ``down`` and the unseed
    touch root-owned state under ``/srv``, the two systemd steps talk to the
    unit manager, and the storage cleanup removes ``/var/lib/docker``. Each
    command carries its own ``sh -c`` so the whole compound body lands inside one
    escalation.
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
    Ubuntu and RedHat entries only -- every other family is left alone -- project
    ``down``, the unseed and the socket quiesce over both families at once, then
    each family's own package teardown from :data:`DEPROVISIONERS`, then the
    shared storage cleanup and the unit-state reset.
    Same error contract: unreachable hosts and rejected escalations raise
    ``HostConnectionError`` / ``PrivilegeError``, a failing transaction or shell
    raises ``CommandError`` naming the host.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in DEPROVISIONERS
    ]
    if not supported:
        return
    await _run_shell(supported, PROJECT_DOWN_COMMAND)
    await _run_shell(supported, PROJECT_CLEANUP_COMMAND)
    await _run_shell(supported, SOCKET_QUIESCE_COMMAND)
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
    await _run_shell(supported, STORAGE_CLEANUP_COMMAND)
    await _run_shell(supported, UNIT_STATE_RESET_COMMAND)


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

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in DEPROVISIONERS
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision =="
        )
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
