# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the apt module's supporting software on Ubuntu hosts.

This is a *usage* example, not part of the library. The apt module drives the
system package manager and its ``apt.ppa`` operation shells out to
``apt-add-repository``, which is provided by the ``software-properties-common``
package -- and the module deliberately does not install it (the missing binary
surfaces as ``CommandNotFoundError``, mirroring Ansible's implicit
``apt_repository`` dependency). This script installs (or removes) that
supporting package, so the examples demonstrate the real ``apt.ppa`` path on a
minimal Ubuntu image. On Ubuntu 26.04 the package is not present by default
(issue #123 measured ``sudo: 'apt-add-repository': command not found``).

The module and its examples are supported on the ``"Ubuntu"`` family only, which
this script records in :data:`SUPPORTED_FAMILIES`: apt and dpkg do not exist on
the RedHat and Alpine demo hosts. Inventory entries of any other family are left
alone and never contacted.

The other example scripts in this directory assume the supporting software is
already present on their hosts and do not call this script to install it; they
only import utility functions such as :func:`inventory_parser` from here. Each
example undoes its own artifacts (removing a keyring, repository entry or
source fragment, or uninstalling a package it installed); anything genuinely
irreversible (such as package upgrades) is noted in that example's docstring.
The supporting package this script installs is not an example artifact and is
never uninstalled by the examples.

``--present True`` (``-p True``, also accepted as ``-p=True``) installs
``software-properties-common`` idempotently through ``apt.packages``;
``--present False`` (``-p False``, also accepted as ``-p=False``) removes it
again with ``apt.packages(present=False)``, leaving unrelated/preexisting host
state alone. Both directions run only on the supported family and are
branch-free so the prepare and apply phases agree.

The module is both importable (``from provision_apt import inventory_parser``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/apt/provision_apt.py --inventory inventory.json --present True
    uv run python examples/modules/apt/provision_apt.py --inventory inventory.json --present False

The basename is deliberately ``provision_apt.py`` rather than ``install.py`` or
``provision.py``: other example directories already own those module names, and
the offline example harness imports every example in one process, where a reused
basename would resolve ``from ... import`` against the wrong directory's cached
helper.
"""

import argparse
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
    apt,
    op,
    run,
    validate_inventory,
)

# Families the apt examples cover. Ubuntu is the only supported family: apt and
# dpkg are Debian-family tools absent from the RedHat and Alpine demo hosts, and
# any other inventory entry is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu",)

# The package owning ``apt-add-repository``, which ``apt.ppa`` runs and never
# installs. Installed by ``--present True`` and removed by ``--present False``.
SUPPORTING_PACKAGES = ("software-properties-common",)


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
    """Build the parser shared by the apt examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def provision_deploy(host: Host) -> Generator[OperationRequest]:
    """Install the supporting package on one supported host.

    Idempotent on the ``AptPackages`` fact, so a host that already carries
    ``software-properties-common`` plans no change and sends nothing. Installing
    writes to the root-owned dpkg database, so the request is flagged
    ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install software-properties-common (apt-add-repository)",
        packages=SUPPORTING_PACKAGES,
        sudo=True,
    )


def deprovision_deploy(host: Host) -> Generator[OperationRequest]:
    """Remove the supporting package from one supported host.

    The exact inverse of :func:`provision_deploy`: ``present=False`` removes
    only ``software-properties-common`` and is idempotent on an absent package.
    """
    yield op(
        apt.packages,
        name="Remove software-properties-common (apt-add-repository)",
        packages=SUPPORTING_PACKAGES,
        present=False,
        sudo=True,
    )


async def provision_apt(inventory: list[dict[str, Any]]) -> None:
    """Install the supporting package on every supported host.

    Entries of an unknown family are left alone entirely. ``run`` drives the
    deploy to completion over the real SSH transport and closes the hosts it
    opened. An unreachable host raises ``HostConnectionError``; a failed
    package transaction raises ``CommandError`` naming the host and command.
    With no supported host in the inventory nothing is contacted.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return
    await run(entries, provision_deploy)


async def deprovision_apt(inventory: list[dict[str, Any]]) -> None:
    """Remove the supporting package on every supported host.

    The mirror of :func:`provision_apt`; unknown families are left alone. Same
    error contract: ``HostConnectionError`` for an unreachable host and
    ``CommandError`` naming the host for a failing package transaction.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return
    await run(entries, deprovision_deploy)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether software-properties-common should be present (True) or absent (False)",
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
        print(f"\n== No host in the 'Ubuntu' family; nothing to {action} ==")
        return

    print(
        "== "
        f"{'Provisioning' if args.present else 'Deprovisioning'} "
        f"software-properties-common on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_apt(inventory)
        else:
            await deprovision_apt(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== software-properties-common ready (apt-add-repository runs on the host) ==")
    else:
        print(
            "== software-properties-common removed "
            "(host back to its pre-provision state) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
