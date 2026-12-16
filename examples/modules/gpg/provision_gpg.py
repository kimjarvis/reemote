# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision GnuPG on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
manages is the shared prerequisite for every other script in this directory:
the reemote ``gpg`` module drives the ``gpg`` client and deliberately does not
install it, and the module drops pyinfra's ``requires_command`` gating, so a
host without gpg exits 127 and the gather raises ``CommandNotFoundError``. The
module reports a missing tool as an error on purpose; this script installs (or
removes) the tool so the examples demonstrate the real ``gpg`` reading paths.

The other example scripts in this directory assume gpg is already present on
their hosts and do not call this script to install it; they only import utility
functions such as :func:`inventory_parser` from here. Run this script
separately to provision the hosts before the examples, or deprovision them
afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions gpg;
``--present False`` (``-p False``, also accepted as ``-p=False``) uninstalls the
package this script installed and returns the hosts to their previous state.
This script is responsible only for installing and uninstalling supporting
software, not for undoing changes made by the example scripts: each example
removes the artifacts it creates (installed keyrings and keyring files, imported
keys, generated keys, ownertrust assignments, staged ``/tmp`` files and
directories).

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y gnupg        # Ubuntu
    sudo dnf -y install gnupg2           # RedHat
    doas apk add gnupg                   # Alpine

Each is a real operation: the deploy yields its family's ``*.packages`` request
(``packages`` set to that family's name above, elevated), driven by ``run`` over
the default ``Host.from_inventory`` factory, so it installs over the real SSH
transport and is idempotent on that manager's installed-packages fact -- a host
that already has the package plans no change and sends nothing. Every
distribution ships the ``gpg`` client under its own name: Ubuntu's deb is
``gnupg`` (already installed on the demo host, so the request no-ops),
Enterprise Linux's RPM is ``gnupg2`` (part of the base image, which is why the
RedHat hosts answer the gpg examples without a fresh install), and Alpine's apk
is ``gnupg`` -- absent from the demo base, the one host this step really
provisions.

Deprovisioning removes only the package this script installs: Alpine's
``gnupg`` apk. Ubuntu and RedHat base images ship GnuPG as part of the system
package-management toolchain (``apt``/``dpkg`` and ``rpm`` use it for signature
verification), so those hosts are left as found and every removal request is
idempotent (a host with no Alpine package plans nothing).

The three deploys carry no ``when`` guard: the family is selected *before* the
deploy runs, because each half needs its own package manager and its own
escalator. :func:`provision_gpg` and :func:`deprovision_gpg` group the inventory
by ``family`` and drive only the matching deploy, so a host is contacted exactly
once and by the manager that exists on it. Elevation differs the same way:
``apt``/``dnf`` write a root-owned package database that ``sudo`` reaches, while
the Alpine host has no ``sudo`` installed at all -- ``sudo apk add`` would die
with ``sh: sudo: not found`` before reaching ``apk`` -- so its request is
flagged ``doas=True`` and the driver runs passwordless ``doas -n``.

The module is both importable (``from provision_gpg import provision_gpg``) and
a standalone program. Pass the inventory file with ``--inventory`` (``-i``) and
the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/gpg/provision_gpg.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_gpg.py`` rather than ``install.py`` or ``provision.py``: other
example directories already own those module names, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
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

# Families the gpg examples cover; an inventory entry of any other family is
# left alone entirely, matching the other examples' self-provisioning scope.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The Ubuntu deb that puts ``gpg`` on the PATH. A module-level tuple, so the
# request kwargs stay hashable and identical in the prepare and apply phases.
UBUNTU_GPG_PACKAGES = ("gnupg",)

# The Enterprise Linux RPM that owns ``/usr/bin/gpg`` -- the gnupg2 name the
# distro uses (the base image already carries it for rpm's own signature
# checks, so the request no-ops there).
REDHAT_GPG_PACKAGES = ("gnupg2",)

# The Alpine apk that ships ``/usr/bin/gpg``: the demo base has no gpg at all,
# so this is the package the gpg examples depend on this helper to add.
ALPINE_GPG_PACKAGES = ("gnupg",)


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
    """Build the parser shared by the gpg examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_gnupg_apt(host: Host) -> Generator[OperationRequest]:
    """Install the ``gpg`` client with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install gnupg``.
    """
    yield op(
        apt.packages,
        name="Install gnupg",
        packages=UBUNTU_GPG_PACKAGES,
        sudo=True,
    )


def install_gnupg_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the ``gpg`` client with ``dnf.packages``.

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, and the ``gnupg2`` RPM resolves on Enterprise
    Linux (it is normally already in the base, so this plans no change). The
    transaction writes the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install gnupg2",
        packages=REDHAT_GPG_PACKAGES,
        sudo=True,
    )


def install_gnupg_apk(host: Host) -> Generator[OperationRequest]:
    """Install the ``gpg`` client with ``apk.packages``.

    Alpine's half of the step asks for ``gnupg``, the apk that owns
    ``/usr/bin/gpg``; ``apk.packages`` is idempotent on
    ``ApkInstalledPackages``. The request is flagged ``doas=True`` rather than
    ``sudo=True``: the Alpine host has no ``sudo``, and the driver runs the
    passwordless ``doas -n apk add gnupg`` that its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install gnupg",
        packages=ALPINE_GPG_PACKAGES,
        doas=True,
    )


def remove_gnupg_apk(host: Host) -> Generator[OperationRequest]:
    """Remove the ``gnupg`` apk on Alpine with ``apk.packages``.

    Only Alpine's package is removed: Ubuntu and RedHat base images ship GnuPG
    as part of their package-management toolchain, so those hosts are left as
    found. ``apk.packages`` with ``present=False`` is idempotent, and the
    request is flagged ``doas=True`` for the sudo-less Alpine host.
    """
    yield op(
        apk.packages,
        name="Remove gnupg",
        packages=ALPINE_GPG_PACKAGES,
        present=False,
        doas=True,
    )


# Each family's provisioning deploy -- its package manager, its gpg-providing
# package and its escalator, frozen into one request each.
PACKAGE_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_gnupg_apt,
    "RedHat": install_gnupg_dnf,
    "Alpine": install_gnupg_apk,
}

# Only Alpine's package is ever removed; Ubuntu and RedHat ship GnuPG with
# their base system and are left as found.
PACKAGE_DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Alpine": remove_gnupg_apk,
}


async def _run_for_families(
    inventory: list[dict[str, Any]],
    table: dict[str, Callable[[Host], Generator[OperationRequest]]],
) -> None:
    """Drive one family-keyed deploy table across the matching hosts."""
    for family, deploy in table.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def provision_gpg(inventory: list[dict[str, Any]]) -> None:
    """Install GnuPG on every host of the three supported families.

    One ``run`` per family, driven by that family's deploy from
    :data:`PACKAGE_PROVISIONERS`: the inventory is grouped by ``family`` first,
    so no host is contacted by a package manager it does not have, and an entry
    of an unknown family is left alone entirely. Returns nothing and prints
    nothing -- it is a pure helper; the caller owns the output.

    Each ``run`` drives its deploy to completion over the real SSH transport and
    closes the hosts it opened. An unreachable host or a rejected escalation
    raises ``HostConnectionError`` / ``PrivilegeError``; a failed install raises
    ``CommandError`` naming the host and the package command. With no host of a
    family in the inventory that family's step is skipped.
    """
    await _run_for_families(inventory, PACKAGE_PROVISIONERS)


async def deprovision_gpg(inventory: list[dict[str, Any]]) -> None:
    """Remove the GnuPG package installed by :func:`provision_gpg`.

    The mirror of :func:`provision_gpg` for the one package this helper adds:
    Alpine's ``gnupg`` apk. Ubuntu and RedHat base images ship GnuPG as part of
    their package-management toolchain, so those hosts are left as found and
    unknown families are left alone entirely. Returns nothing and prints
    nothing -- the caller owns the output.
    """
    await _run_for_families(inventory, PACKAGE_DEPROVISIONERS)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether gnupg should be present (True) or absent (False)",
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

    action = "provision" if args.present else "deprovision"
    supported = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not supported:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    table = PACKAGE_PROVISIONERS if args.present else PACKAGE_DEPROVISIONERS
    hosts = [
        entry["host"] for entry in supported if entry.get("family") in table
    ]
    if not hosts:
        print(
            "\n== Ubuntu and RedHat ship GnuPG in their base system; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} gpg on: "
        f"{', '.join(hosts)} =="
    )
    if not args.present:
        left = [
            entry["host"]
            for entry in supported
            if entry.get("family") not in table
        ]
        if left:
            print(
                "== Ubuntu and RedHat hosts left as found (GnuPG ships in the "
                f"base system): {', '.join(left)} =="
            )
    try:
        if args.present:
            await provision_gpg(inventory)
        else:
            await deprovision_gpg(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== gpg ready (gpg --version runs on the host) ==")
    else:
        print("== gpg removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
