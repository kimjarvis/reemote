# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the Go toolchain on the demo hosts.

This is a *usage* example, not part of the library. It is the standalone
prerequisite and teardown program for every script in this directory: the
reemote ``go`` module reads and mutates the ``go install`` binaries through the
``go`` toolchain and deliberately does not install it, and no demo host ships
``go`` or a Go workspace until it is asked for. It is run separately from the
examples with a required inventory file (``--inventory``, ``-i``, help
"inventory file", no default) and a required boolean desired state
(``--present``, ``-p``)::

    uv run python examples/modules/go/provision_go.py --inventory inventory.json --present True
    uv run python examples/modules/go/provision_go.py --inventory inventory.json --present False

``--present True`` installs only the supporting Go toolchain on the supported
families -- the reemote equivalent of one shell command per family::

    sudo apt-get install -y golang-go    # Ubuntu
    sudo dnf -y install golang           # RedHat
    doas apk add go                      # Alpine

Each is a real operation: the deploy yields its family's ``*.packages`` request
(elevated, idempotent on that manager's installed-packages fact -- a host that
already has the package plans no change and sends nothing). Each distribution
names the toolchain package differently but puts the same ``/usr/bin/go`` on the
PATH: Debian and Ubuntu ship ``golang-go``, Enterprise Linux ships ``golang``
from AppStream, and Alpine ships ``go``. The three deploys carry no ``when``
guard: the inventory is grouped by ``family`` first, so no host is contacted by
a package manager it does not have, and an unknown family is left alone.
``apt``/``dnf`` write a root-owned package database that ``sudo`` reaches, while
Alpine has no ``sudo`` at all, so its request uses passwordless ``doas=True``.

``--present False`` reverses only that installation: Ubuntu purges the
``golang-go`` deb (``purge=True``), Enterprise Linux removes the ``golang`` RPM,
and Alpine deletes the ``go`` apk. Each removal is one fact-gated request, so a
host that never had the package plans no change, and unrelated or pre-existing
host state is left untouched. GOPATH-style build trees live in the login user's
home and belong to the examples' own runs, not to provisioning.

The examples assume the toolchain is already present and only import utility
functions such as :func:`inventory_parser` from this helper -- they never call
it. The examples undo their own host changes; this helper owns only the
supporting software.

The module is importable and also runnable on its own. The basename is
deliberately ``provision_go.py`` rather than ``install.py`` or ``provision.py``:
the offline example harness imports every example in one process, where a
reused basename would resolve ``from ... import`` against the wrong directory's
cached helper.
"""

import argparse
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

# The families this helper knows how to provision. The three are all of
# reemote's families, so no example carries a family guard or a Prohibited
# matrix marker.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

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


def remove_golang_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the golang-go deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove golang-go",
        packages=UBUNTU_GO_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_golang_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the golang RPM (one branch-free, fact-gated request)."""
    yield op(
        dnf.packages,
        name="Remove golang",
        packages=REDHAT_GO_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_golang_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the go apk.

    Flagged ``doas=True``: the Alpine host has no ``sudo`` and its
    ``/etc/doas.conf`` allows the passwordless ``apk del``.
    """
    yield op(
        apk.packages,
        name="Remove go",
        packages=ALPINE_GO_PACKAGES,
        present=False,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager, its
# toolchain package and its escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_golang_apt,
    "RedHat": install_golang_dnf,
    "Alpine": install_golang_apk,
}


# Each family's teardown deploy, keyed exactly like PROVISIONERS.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_golang_apt,
    "RedHat": remove_golang_dnf,
    "Alpine": remove_golang_apk,
}


async def provision_go(inventory: list[dict[str, Any]]) -> None:
    """Install the Go toolchain on every host of the three supported families.

    The shared prerequisite the go examples assume before their own logic. One
    ``run`` per family, driven by that family's deploy from :data:`PROVISIONERS`:
    the inventory is grouped by ``family`` first, so no host is contacted by a
    package manager it does not have, and an entry of an unknown family is left
    alone entirely. Returns nothing and prints nothing -- it is a pure helper;
    this module's :func:`main` owns the output.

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


async def deprovision_go(inventory: list[dict[str, Any]]) -> None:
    """Remove the Go toolchain on every supported inventory host.

    The mirror of :func:`provision_go`: group by ``family``, ``run`` that
    family's removal deploy, leave unknown families alone. Same error contract:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing transaction.
    """
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the go examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether go should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} go on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_go(inventory)
        else:
            await deprovision_go(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== go ready (go version runs on the host) ==")
    else:
        print("== go removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
