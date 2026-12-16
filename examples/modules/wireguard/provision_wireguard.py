# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision WireGuard on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``wireguard`` module drives the ``wg`` and ``wg-quick`` tools and
deliberately does not install them. Modern Ubuntu and Enterprise Linux kernels
already carry the WireGuard kernel module, so installation only needs the
user-space tools. The three families reemote supports are covered -- Ubuntu
through ``apt.packages`` under ``sudo``, RedHat through ``dnf.packages`` under
``sudo`` with the repository-release package enabled first, and Alpine through
``apk.packages`` under passwordless ``doas``.

The other example scripts in this directory assume WireGuard is already
present on their hosts and do not call this script to install it; they only
import utility functions such as :func:`inventory_parser` and
:func:`privilege_kwargs` from here. Run this script separately to provision
the hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
WireGuard:

* Ubuntu installs ``wireguard`` and ``wireguard-tools`` from the archive; the
  ``wireguard`` package depends on ``wireguard-tools`` and the meta-package is
  what the distribution documents.
* RedHat enables EPEL first with a leading ``epel-release`` request, then
  installs ``wireguard-tools`` from the now-enabled repository. Both demo
  Enterprise Linux hosts need that repository release package because
  ``wireguard-tools`` is not in the base repositories. The two transactions
  are separate because one ``dnf`` transaction cannot see a repository file
  another transaction of the same run writes; both are idempotent on the
  installed-packages fact.
* Alpine installs ``wireguard-tools`` (the ``wg`` and ``wg-quick`` commands)
  plus ``wireguard-tools-openrc``, which provides the ``/etc/init.d/wg-quick``
  OpenRC service script used by the Alpine service examples. That package is
  available on Alpine 3.20 and later, matching the demo hosts.

``--present False`` (``-p False``, also accepted as ``-p=False``) reverses the
same installations: Ubuntu removes ``wireguard`` and ``wireguard-tools``,
Alpine removes ``wireguard-tools-openrc`` and ``wireguard-tools``, and RedHat
removes ``wireguard-tools`` then ``epel-release`` in reverse order. Every
request is fact-gated, so a converged host plans no change and a second
provisioning or deprovisioning run is a no-op. On an Enterprise Linux host
that ships an EPEL repository file without owning it through the
``epel-release`` RPM, removing ``epel-release`` is a no-op.

The example interface configurations carry no firewall rules, so this
provisioner does not install ``iptables`` or ``nftables`` (install whichever
your own tunnels need). Standard kernels already include WireGuard, so the
``wireguard-go`` userspace fallback is not installed either.

This script is responsible only for installing and uninstalling supporting
software, not for undoing every change made by the example scripts. Each
example snapshots and restores its own host changes -- tools or forwarding,
keys, configuration files, service and OpenRC link state -- so the shared
demo hosts come back as the sweep found them. The module's own
``wireguard.install_wireguard`` operation is demonstrated separately by
``wireguard_install.py``; this provisioner installs the same supporting tools
through the package operations named above.

Provisioning is the reemote equivalent of::

    sudo apt update && sudo apt install -y wireguard wireguard-tools        # Ubuntu
    sudo dnf install -y epel-release && sudo dnf install -y wireguard-tools # RedHat
    doas apk add wireguard-tools wireguard-tools-openrc                     # Alpine

The module is both importable (``from provision_wireguard import
provision_wireguard``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``),
for example::

    uv run python examples/modules/wireguard/provision_wireguard.py --inventory inventory.json --present True
    uv run python examples/modules/wireguard/provision_wireguard.py --inventory inventory.json --present False

Use ``--present False`` to deprovision. The basename is deliberately
``provision_wireguard.py`` rather than ``install.py`` or ``provision.py``: the
flatpak, gem, lxd, go, cargo, rustup and server example directories already
own those module names, and the offline example harness imports every example
in one process, where a reused basename would resolve ``from ... import``
against the wrong directory's cached helper.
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

# Families the WireGuard examples cover. All three reemote families are
# supported; an inventory entry of any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: Ubuntu and RedHat ship passwordless sudo,
# while a stock Alpine image ships only passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The Ubuntu package set: the meta-package plus its user-space tools. A
# module-level tuple, so the request kwargs stay hashable.
WIREGUARD_UBUNTU_PACKAGES = ("wireguard", "wireguard-tools")

# The EPEL repository-release package, enabled on Enterprise Linux before the
# wireguard-tools transaction. A module-level tuple for hashable request args.
EPEL_PACKAGES = ("epel-release",)

# The RedHat WireGuard tools package, served from EPEL.
WIREGUARD_REDHAT_PACKAGES = ("wireguard-tools",)

# The Alpine package set: the user-space tools plus the OpenRC service script
# (available since Alpine 3.20) the Alpine service examples use.
WIREGUARD_ALPINE_PACKAGES = ("wireguard-tools", "wireguard-tools-openrc")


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
    """Build the parser shared by the WireGuard examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def install_wireguard_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install WireGuard on Ubuntu with ``apt.packages``.

    The Ubuntu half. ``apt.packages`` is idempotent on the ``AptPackages``
    fact: a host that already has both packages plans no change. Installing
    writes the root-owned dpkg database, so the request is flagged
    ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install WireGuard",
        packages=WIREGUARD_UBUNTU_PACKAGES,
        sudo=True,
    )


def remove_wireguard_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Uninstall WireGuard on Ubuntu with ``apt.packages``.

    The Ubuntu deprovisioning half. The request is fact-gated: an already
    absent package plans no change. It writes the root-owned dpkg database, so
    the request is flagged ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Remove WireGuard",
        packages=WIREGUARD_UBUNTU_PACKAGES,
        present=False,
        sudo=True,
    )


def install_wireguard_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install WireGuard tools with ``dnf.packages``.

    The RedHat half, as two ordered requests in one branch-free deploy so the
    prepare and apply sequences match: the ``epel-release`` transaction first,
    then the ``wireguard-tools`` transaction that reads the now-enabled
    repository. Both are idempotent on the installed-packages fact, and both
    write the root-owned rpm database, so each is flagged ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Enable EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install WireGuard tools",
        packages=WIREGUARD_REDHAT_PACKAGES,
        sudo=True,
    )


def remove_wireguard_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove WireGuard tools, then EPEL, with ``dnf.packages``.

    The RedHat deprovisioning half, in reverse order of installation: the
    ``wireguard-tools`` RPM first, then the ``epel-release`` RPM. Both are
    fact-gated, so an absent package plans no change; an Enterprise Linux host
    that ships an EPEL repository file without owning it through the
    ``epel-release`` RPM therefore leaves the repository file alone.
    """
    yield op(
        dnf.packages,
        name="Remove WireGuard tools",
        packages=WIREGUARD_REDHAT_PACKAGES,
        present=False,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Remove EPEL repository",
        packages=EPEL_PACKAGES,
        present=False,
        sudo=True,
    )


def install_wireguard_alpine(host: Host) -> Generator[OperationRequest]:
    """Install WireGuard and the OpenRC script with ``apk.packages``.

    The Alpine half. ``apk.packages`` is idempotent on the
    ``ApkInstalledPackages`` fact: a host that already has both packages plans
    no change. Installing writes the root-owned apk database, so the request is
    flagged ``doas=True``: a stock Alpine image has no ``sudo``, and the driver
    runs the passwordless ``doas -n apk add`` its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install WireGuard",
        packages=WIREGUARD_ALPINE_PACKAGES,
        doas=True,
    )


def remove_wireguard_alpine(host: Host) -> Generator[OperationRequest]:
    """Remove WireGuard and the OpenRC script with ``apk.packages``.

    The Alpine deprovisioning half. The request is fact-gated: an already
    absent package plans no change. It writes the root-owned apk database, so
    the request is flagged ``doas=True``.
    """
    yield op(
        apk.packages,
        name="Remove WireGuard",
        packages=WIREGUARD_ALPINE_PACKAGES,
        present=False,
        doas=True,
    )


# Each supported family's provisioning and deprovisioning deploy -- its package
# manager, elevated with sudo on Ubuntu/RedHat and passwordless doas on Alpine.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_wireguard_ubuntu,
    "RedHat": install_wireguard_redhat,
    "Alpine": install_wireguard_alpine,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_wireguard_ubuntu,
    "RedHat": remove_wireguard_redhat,
    "Alpine": remove_wireguard_alpine,
}


async def provision_wireguard(inventory: list[dict[str, Any]]) -> None:
    """Install WireGuard on every Ubuntu, RedHat and Alpine host.

    One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`; the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have, and an entry of an
    unknown family is left alone entirely. Returns nothing and prints nothing --
    the caller owns the output. Each ``run`` drives its deploy to completion
    over the real SSH transport and closes the hosts it opened. With no host of
    a family in the inventory that family's step is skipped.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_wireguard(inventory: list[dict[str, Any]]) -> None:
    """Remove WireGuard on every Ubuntu, RedHat and Alpine host.

    The mirror of :func:`provision_wireguard`: group by ``family``, ``run`` that
    family's removal deploy from :data:`DEPROVISIONERS`, and leave unknown
    families alone. Ubuntu and Alpine remove their WireGuard packages; RedHat
    removes ``wireguard-tools`` then ``epel-release``. Same error contract:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing transaction.
    """
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether wireguard should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} wireguard on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_wireguard(inventory)
        else:
            await deprovision_wireguard(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== wireguard ready (wg --version and wg-quick run on the host) ==")
    else:
        print("== wireguard removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
