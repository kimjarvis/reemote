# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision ufw on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``ufw`` module drives the ``ufw`` CLI and deliberately does not
install it. ufw is packaged in the Ubuntu and Alpine archives, so the operation
examples target the two families reemote supports for ufw -- ``apt.packages``
under ``sudo`` on Ubuntu and ``apk.packages`` under passwordless ``doas`` on
Alpine -- and leave hosts of any other family (including the RedHat demo hosts,
where ufw is unsupported and not recommended) alone entirely.

The other example scripts in this directory assume ufw is already present on
their hosts and do not call this script to install it; they only import utility
functions such as :func:`inventory_parser` from here. Run this script separately
to provision the hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions ufw:
on Ubuntu it installs the ``ufw`` deb through ``apt.packages`` under
``sudo=True``; on Alpine it installs the ``ufw`` apk through ``apk.packages``
under passwordless ``doas=True`` (a stock Alpine image ships no ``sudo``).
Both package operations are idempotent on their installed-packages facts, so a
second provisioning run plans no change. ``--present False`` (``-p False``,
also accepted as ``-p=False``) reverses the same packages: it removes ``ufw``
from both Ubuntu and Alpine. Installing ufw does not activate the firewall, so
no service is started or stopped here.

This script is responsible only for installing and uninstalling supporting
software, not for undoing every change made by the example scripts. Each
operation example snapshots and restores its own ufw state (rules, defaults,
logging and active flag), and ``ufw_state.py`` owns the ``ufw-*`` chain sweep
that clears chains a failed or interrupted restore leaves behind. Neither that
example residue nor any other demo artifact belongs in this provisioner.

Provisioning is the reemote equivalent of::

    sudo apt-get install -y ufw    # Ubuntu
    doas apk add ufw               # Alpine

The module is both importable (``from provision_ufw import provision_ufw``) and
a standalone program. Pass the inventory file with ``--inventory`` (``-i``) and
the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/ufw/provision_ufw.py --inventory inventory.json --present True
    uv run python examples/modules/ufw/provision_ufw.py --inventory inventory.json --present False

Use ``--present False`` to deprovision. The basename is deliberately
``provision_ufw.py`` rather than ``install.py`` or ``provision.py``: the flatpak
and server example directories already own those module names, and the offline
example harness imports every example in one process, where a reused basename
would resolve ``from ... import`` against the wrong directory's cached helper.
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
    op,
    run,
    validate_inventory,
)

# Families the ufw examples cover; an inventory entry of any other family is
# left alone entirely (ufw is unsupported and not recommended on RedHat).
SUPPORTED_FAMILIES = ("Ubuntu", "Alpine")

# The escalation tool per OS family: Ubuntu ships passwordless sudo, while a
# stock Alpine image ships only passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "Alpine": "doas"}

# The package each family needs for the ufw CLI. Both Ubuntu and Alpine carry
# ufw in their archives, so one tuple serves both. Module-level tuple, so the
# request kwargs stay hashable.
UFW_PACKAGES = ("ufw",)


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
    """Build the parser shared by the ufw examples for their inventory path."""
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


def install_ufw_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install the ufw deb with ``apt.packages``.

    The Ubuntu half. ``apt.packages`` is idempotent on the ``AptPackages``
    fact: a host that already has ufw plans no change. Installing writes the
    root-owned dpkg database, so the request is flagged ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install ufw",
        packages=UFW_PACKAGES,
        sudo=True,
    )


def remove_ufw_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Uninstall the ufw deb with ``apt.packages``.

    The Ubuntu deprovisioning half. The request is fact-gated: an already
    absent package plans no change. It writes the root-owned dpkg database, so
    the request is flagged ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Remove ufw",
        packages=UFW_PACKAGES,
        present=False,
        sudo=True,
    )


def install_ufw_alpine(host: Host) -> Generator[OperationRequest]:
    """Install the ufw apk with ``apk.packages``.

    The Alpine half. ``apk.packages`` is idempotent on the
    ``ApkInstalledPackages`` fact: a host that already has ufw plans no change.
    Installing writes the root-owned apk database, so the request is flagged
    ``doas=True``: a stock Alpine image has no ``sudo``, and the driver runs the
    passwordless ``doas -n apk add ufw`` its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install ufw",
        packages=UFW_PACKAGES,
        doas=True,
    )


def remove_ufw_alpine(host: Host) -> Generator[OperationRequest]:
    """Uninstall the ufw apk with ``apk.packages``.

    The Alpine deprovisioning half. The request is fact-gated: an already
    absent package plans no change. It writes the root-owned apk database, so
    the request is flagged ``doas=True``.
    """
    yield op(
        apk.packages,
        name="Remove ufw",
        packages=UFW_PACKAGES,
        present=False,
        doas=True,
    )


# Each supported family's provisioning and deprovisioning deploy -- its package
# manager, elevated with sudo on Ubuntu and passwordless doas on Alpine.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_ufw_ubuntu,
    "Alpine": install_ufw_alpine,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_ufw_ubuntu,
    "Alpine": remove_ufw_alpine,
}


async def provision_ufw(inventory: list[dict[str, Any]]) -> None:
    """Install ufw on every Ubuntu and Alpine host.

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


async def deprovision_ufw(inventory: list[dict[str, Any]]) -> None:
    """Remove ufw on every Ubuntu and Alpine host.

    The mirror of :func:`provision_ufw`: group by ``family``, ``run`` that
    family's removal deploy from :data:`DEPROVISIONERS`, and leave unknown
    families alone. Both supported families remove ``ufw`` through their own
    package manager. Same error contract: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing transaction.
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
        help="whether ufw should be present (True) or absent (False)",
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
            "\n== No host in the 'Ubuntu' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} ufw on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_ufw(inventory)
        else:
            await deprovision_ufw(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== ufw ready (ufw status runs on the host) ==")
    else:
        print("== ufw removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
