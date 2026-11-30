# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the Go toolchain on the demo hosts before the go examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script in this directory: the reemote ``go`` module
reads and mutates the ``go install`` binaries through the ``go`` toolchain and
deliberately does not install it, and no demo host ships ``go`` or a Go
workspace until it is asked for. Without the tooling the fact commands resolve
an empty bin directory and answer ``[]``/``{}``/``None`` -- a valid but
uninteresting read -- and the operation shells fail with
``CommandNotFoundError``, so this module installs the compiler first, letting the
examples demonstrate the real ``go version -m`` listing path (and any ``go
install`` binaries already there). It provisions on every host family the shared
inventory holds, because every sibling example now runs on all three of them.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y golang-go    # Ubuntu
    sudo dnf -y install golang           # RedHat
    doas apk add go                      # Alpine

Each is a real operation: the deploy yields its family's ``*.packages`` request
(``packages`` set to that family's name above, elevated), driven by ``run`` over
the default ``Host.from_inventory`` factory, so it installs over the real SSH
transport and is idempotent on that manager's installed-packages fact -- a host
that already has the package plans no change and sends nothing. Each distribution
names the toolchain package differently but puts the same ``/usr/bin/go`` on the
PATH: Debian and Ubuntu ship ``golang-go`` (the deb's own binary lives at
``/usr/lib/go-1.22/bin/go``), Enterprise Linux ships ``golang`` from AppStream
(``/usr/lib/golang/bin/go``), and Alpine ships ``go`` (``/usr/lib/go/bin/go``).
The one name per family is all the fact commands and the operation shells need.

The three deploys carry no ``when`` guard: the family is selected *before* the
deploy runs, because each half needs its own package manager and its own
escalator. ``provision_go`` groups the inventory by ``family`` and drives only
the matching deploy, so a host is contacted exactly once and by the manager that
exists on it. Elevation differs the same way: ``apt``/``dnf`` write a root-owned
package database that ``sudo`` reaches, while the Alpine host has no ``sudo``
installed at all -- ``sudo apk add`` would die with ``sh: sudo: not found``
before reaching ``apk`` -- so its request is flagged ``doas=True`` and the driver
runs passwordless ``doas -n``.

The module is importable (``from provision_go import provision_go``) and also
runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/go/provision_go.py

The basename is deliberately ``provision_go.py`` rather than ``install.py`` or
``provision.py``: the flatpak, gem, lxd and server example directories already
own those module names, and the offline example harness imports every example
in one process, where a reused basename would resolve ``from ... import``
against the wrong directory's cached helper.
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
    apk,
    apt,
    dnf,
    op,
    run,
    validate_inventory,
)

# The Ubuntu deb that puts ``go`` (the compiler and the module's fact commands'
# only dependency) on the PATH. A module-level tuple, so the request kwargs stay
# hashable and identical in the prepare and apply phases.
UBUNTU_GO_PACKAGES = ("golang-go",)

# The Enterprise Linux RPM that owns ``/usr/bin/go`` -- the name AppStream ships
# the toolchain under on CentOS Stream/RHEL (``golang-go`` does not exist there).
REDHAT_GO_PACKAGES = ("golang",)

# The Alpine apk that owns ``/usr/bin/go``: Alpine names the package after the
# language, so neither the deb's ``golang-go`` nor the RPM's ``golang`` exists.
ALPINE_GO_PACKAGES = ("go",)


def install_golang_apt(host: Host) -> Generator[OperationRequest]:
    """Install the Go toolchain with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install golang-go``.
    """
    yield op(
        apt.packages,
        name="Install golang-go",
        packages=UBUNTU_GO_PACKAGES,
        sudo=True,
    )


def install_golang_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the Go toolchain with ``dnf.packages``.

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, and the ``golang`` RPM resolves from AppStream on
    Enterprise Linux. The transaction writes the root-owned rpm database, hence
    ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install golang",
        packages=REDHAT_GO_PACKAGES,
        sudo=True,
    )


def install_golang_apk(host: Host) -> Generator[OperationRequest]:
    """Install the Go toolchain with ``apk.packages``.

    Alpine's half of the step asks for ``go``, the apk that owns
    ``/usr/bin/go``; ``apk.packages`` is idempotent on
    ``ApkInstalledPackages``. The request is flagged ``doas=True`` rather than
    ``sudo=True``: the Alpine host has no ``sudo``, and the driver runs the
    passwordless ``doas -n apk add go`` that its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install go",
        packages=ALPINE_GO_PACKAGES,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager, its
# toolchain package and its escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_golang_apt,
    "RedHat": install_golang_dnf,
    "Alpine": install_golang_apk,
}


async def provision_go(inventory: list[dict[str, Any]]) -> None:
    """Install the Go toolchain on every host of the three supported families.

    The shared prerequisite the go examples await before their own logic. One
    ``run`` per family, driven by that family's deploy from :data:`PROVISIONERS`:
    the inventory is grouped by ``family`` first, so no host is contacted by a
    package manager it does not have, and an entry of an unknown family is left
    alone entirely. Returns nothing and prints nothing -- it is a pure helper;
    the caller (an example's ``main`` or this module's) owns the output.

    Each ``run`` drives its deploy to completion over the real SSH transport and
    closes the hosts it opened. An unreachable host or a rejected escalation
    raises ``HostConnectionError`` / ``PrivilegeError``; a failed install raises
    ``CommandError`` naming the host and the package command. With no host of a
    family in the inventory that family's step is skipped.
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
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    provisioned = False
    for family in PROVISIONERS:
        hosts = [entry["host"] for entry in inventory if entry.get("family") == family]
        if not hosts:
            continue
        provisioned = True
        print(f"== Provisioning go on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_go(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== go ready (go version runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
