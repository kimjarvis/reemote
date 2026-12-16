# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision netplan on the Ubuntu demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``netplan`` module drives the ``netplan`` command line and manages
``/etc/netplan``, and it deliberately does not install the tool. The facts
(``NetplanConfig``, ``NetplanRenderer``, ``NetplanFiles`` and ``NetplanFile``)
shell out to ``netplan get``/``find``, the write operation runs ``netplan
generate`` when it validates, and only ``apply`` runs ``netplan apply`` or
``netplan try``. A host without the generator answers with exit 127 or a
missing directory rather than the real read/write flow.

The other example scripts in this directory assume netplan is already present
on their Ubuntu hosts and do not call this script to install it; they only
import utility functions such as :func:`inventory_parser` from here. Run this
script separately to provision the hosts before the examples, or deprovision
them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) ensures the
generator; ``--present False`` (``-p False``, also accepted as ``-p=False``) is
the teardown direction. ``netplan.io`` is Ubuntu's own network configuration
generator and a base-image package on every Ubuntu host, so the provision
request is an idempotent ``apt.packages`` fact-gated request that plans no
change on a stock host and installs the deb on a minimal image that lacks it.
Removing it would strip a core distribution package that the running network
depends on rather than restore the pre-sweep state, so the shipped deprovision
is an explicit no-op with a clear message;
:data:`REMOVE_BASE_PACKAGE` encodes that decision and can be lifted only on a
host where netplan was genuinely added by this program.

Provisioning is the reemote equivalent of one shell command on Ubuntu::

    sudo apt-get install -y netplan.io

Deprovisioning (when :data:`REMOVE_BASE_PACKAGE` is lifted) is the mirror::

    sudo apt-get purge -y netplan.io

Only the ``"Ubuntu"`` family is supported and listed in :data:`SUPPORTED_FAMILIES`.
The ``"RedHat"`` family is deliberately absent: Reemote previously ran netplan
there through EPEL, but that support was dropped. ``"Alpine"`` has no netplan
package at all. The module's examples guard themselves to Ubuntu
(``is_netplan_host``), so a host of another family is skipped by the guard and
is never contacted by this helper.

Every package request writes the root-owned package database, so it is flagged
``sudo=True``. ``provision_netplan`` groups the inventory by ``family`` and
drives only the matching deploy, so no host is contacted by a package manager
it does not have; ``main`` opens no session when no Ubuntu host is in the
inventory.

The module is both importable (``from provision_netplan import provision_netplan``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/netplan/provision_netplan.py --inventory inventory.json --present True
    uv run python examples/modules/netplan/provision_netplan.py --inventory inventory.json --present False

The basename is deliberately
``provision_netplan.py`` rather than ``provision.py``: the server example
directory owns that module name, and the offline example harness imports every
example in one process, where a reused basename would resolve ``from ... import``
against the wrong directory's cached helper. It is self-contained for the same
reason -- it does not import another directory's helper.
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
    apt,
    op,
    run,
    validate_inventory,
)

# The only family whose hosts carry the netplan generator in this suite.
SUPPORTED_FAMILIES = ("Ubuntu",)

# The Ubuntu deb that owns the ``netplan`` executable and the ``/etc/netplan``
# directory. Ubuntu's default generator, so on a stock server host this request
# is already satisfied and plans no change. A module-level tuple keeps the
# request kwargs hashable and identical across the prepare and apply phases.
UBUNTU_NETPLAN_PACKAGES = ("netplan.io",)

# netplan.io is a base-image package on Ubuntu; removing it would strip distro
# tooling rather than restore pre-sweep state. Keep by default.
REMOVE_BASE_PACKAGE = False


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
    """Build the parser shared by the netplan examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_netplan_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Ensure Ubuntu's ``netplan.io`` deb with ``apt.packages``.

    A branch-free deploy yielding one request, so the prepare and apply sequences
    match. ``apt.packages`` is idempotent on the ``AptPackages`` fact: a host that
    already has the deb (every stock Ubuntu server) plans no change and sends
    nothing. Installing writes the root-owned APT state, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install netplan.io",
        packages=UBUNTU_NETPLAN_PACKAGES,
        sudo=True,
    )


# Each inventory family's provisioning deploy -- its package manager and its
# netplan package. Only Ubuntu carries netplan in this suite.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_netplan_ubuntu,
}


def remove_netplan_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Purge the ``netplan.io`` deb (one fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove netplan.io",
        packages=UBUNTU_NETPLAN_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


# Empty unless the base-image exception above is lifted.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = (
    {"Ubuntu": remove_netplan_ubuntu} if REMOVE_BASE_PACKAGE else {}
)


async def provision_netplan(inventory: list[dict[str, Any]]) -> None:
    """Install the netplan generator on every Ubuntu host in ``inventory``.

    The shared prerequisite for the directory's examples. The inventory is
    grouped by ``family`` and each family runs only its own deploy from
    :data:`PROVISIONERS`, so no host is contacted by a package manager it does
    not have and an entry of another family is left alone entirely. Each
    ``run`` owns and closes its hosts. Returns nothing and prints nothing -- it
    is a pure helper; the caller owns the output.

    An unreachable host or a rejected sudo credential raises
    ``HostConnectionError`` / ``PrivilegeError``; a failing package transaction
    raises ``CommandError`` naming the host and the command. With no Ubuntu host
    in the inventory nothing is contacted.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_netplan(inventory: list[dict[str, Any]]) -> None:
    """Remove netplan from the hosts where the flag allows it.

    The mirror of :func:`provision_netplan`: group by ``family``, ``run`` that
    family's removal deploy from :data:`DEPROVISIONERS`, and leave unknown
    families alone. With the default :data:`REMOVE_BASE_PACKAGE` flag no family
    is listed, so nothing is contacted.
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
        help="whether netplan should be present (True) or absent (False)",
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

    if not args.present and not DEPROVISIONERS:
        print(
            "\n== netplan.io is base-image-owned (REMOVE_BASE_PACKAGE is False); "
            "nothing to deprovision =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} netplan on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_netplan(inventory)
        else:
            await deprovision_netplan(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== netplan ready (netplan get runs on the host) ==")
    else:
        print("== netplan removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
