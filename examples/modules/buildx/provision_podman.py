# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision Podman on the Ubuntu and RedHat hosts for the buildx examples.

Enterprise Linux (the AlmaLinux 10 demo host this suite now targets) ships no
``docker`` or ``buildx`` package, so the Docker Buildx CLI these examples used to
drive is simply absent -- ``docker buildx version`` exits 127 and the fact read
raises ``CommandNotFoundError``. The EL-native container runtime is Podman, which
the examples now use instead of Docker. Podman is not installed on a bare EL10
base image either, so this helper installs it first.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y podman     # Ubuntu
    sudo dnf -y install podman         # RedHat

Each is a real operation: the deploy yields its family's ``*.packages`` request
(``packages`` set to ``("podman",)``, elevated), driven by ``run`` over the default
``Host.from_inventory`` factory, so it installs over the real SSH transport and is
idempotent on that manager's installed-packages fact -- a host that already has
podman plans no change and sends nothing.

``provision_podman`` groups the inventory by ``family`` and drives only the
matching deploy, so no host is contacted by a package manager it does not have.
The two supported families both elevate with ``sudo`` (``apt``/``dnf`` write a
root-owned package database). Alpine is deliberately left out of the table: this
suite is scoped to the Ubuntu and RedHat container-runtime path, so a host of any
other family is neither provisioned nor contacted.

The module is importable (``from provision_podman import provision_podman``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/buildx/provision_podman.py

The basename is deliberately ``provision_podman.py`` rather than ``install.py`` or
``provision.py``: the flatpak and server example directories already own those
module names, and the offline example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against the
wrong directory's cached helper.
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
    apt,
    dnf,
    op,
    run,
    validate_inventory,
)

# The podman package name is identical on both families; a module-level tuple so
# the request kwargs stay hashable and identical in the prepare and apply phases.
PODMAN_PACKAGES = ("podman",)


def install_podman_apt(host: Host) -> Generator[OperationRequest]:
    """Install Podman with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in the
    prepare and apply phases. ``apt.packages`` is idempotent on the ``AptPackages``
    fact: a host that already has the deb plans no change. Installing writes the
    root-owned dpkg database, so the request is flagged ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install podman",
        packages=PODMAN_PACKAGES,
        sudo=True,
    )


def install_podman_dnf(host: Host) -> Generator[OperationRequest]:
    """Install Podman with ``dnf.packages``.

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, so a host that already has the RPM plans no change.
    The transaction writes the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install podman",
        packages=PODMAN_PACKAGES,
        sudo=True,
    )


# Each supported inventory family's provisioning deploy -- its package manager and
# its escalator, frozen into one request each. An entry of another family is left
# alone entirely.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_podman_apt,
    "RedHat": install_podman_dnf,
}


async def provision_podman(inventory: list[dict[str, Any]]) -> None:
    """Install Podman on every host of the Ubuntu and RedHat families.

    The shared prerequisite the buildx examples await before their own gather or
    deploy. One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no host
    is contacted by a package manager it does not have, and a family with no host
    in the inventory is skipped. Returns nothing and prints nothing -- it is a pure
    helper; the caller owns the output. An unreachable host or a rejected
    escalation raises ``HostConnectionError`` / ``PrivilegeError``; a failed
    install raises ``CommandError`` naming the host and the package command.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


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

    provisioned = False
    for family in PROVISIONERS:
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if not hosts:
            continue
        provisioned = True
        print(f"== Provisioning podman on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        await provision_podman(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== podman ready (podman build/image/container/prune run) ==")


if __name__ == "__main__":
    asyncio.run(main())
