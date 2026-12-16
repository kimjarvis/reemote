# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the supporting tools for the files examples.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for the example scripts in this directory:
the reemote ``files`` module drives files, transfers and archives but
deliberately does not install the external command-line tools some of its
operations shell out to. Two examples use host-side tools:

* ``files_download.py`` has the target fetch a URL itself with ``curl`` (or
  ``wget``), so it needs an HTTP client on the host.
* ``files_unarchive.py`` extracts ``.tar.gz`` archives with ``tar`` on the host.
  ``tar`` is not provisioned here: every supported family ships it in its base
  image (Ubuntu's ``dpkg`` depends on ``tar``, RedHat includes GNU ``tar``, and
  Alpine's BusyBox provides the ``tar`` applet), and removing it on Ubuntu
  would break the package manager.
* ``dnf_put_get.py`` installs and removes the ``tree`` package with
  ``dnf.packages``; that package is example residue and is undone by the
  example itself, not by this provisioner.

RedHat is left untouched in both directions: ``rpm`` itself requires the
``curl`` package, so it ships in every RedHat-family base image and removing it
would break ``dnf``/``rpm``.

The other example scripts in this directory assume ``curl`` is already present
on their hosts and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser` from here. Run this script
separately to provision the hosts before the examples, or deprovision them
afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) installs
``curl`` on the Ubuntu and Alpine hosts:

* **Ubuntu** installs the package through ``apt.packages`` with ``sudo=True``
  -- the equivalent of ::

      sudo apt-get update
      sudo apt-get install -y curl

* **Alpine** installs the package through ``apk.packages`` with ``doas=True``,
  because stock Alpine ships no ``sudo`` binary, only passwordless ``doas`` --
  the equivalent of ::

      doas apk add curl

Both steps are idempotent and fact-gated: ``apt.packages`` and
``apk.packages`` compare against the installed-packages fact, so a host that
already carries ``curl`` plans no change and sends nothing. RedHat hosts are
left as found, and an inventory entry of any other family is left alone
entirely.

``--present False`` (``-p False``, also accepted as ``-p=False``) reverses
that provisioning by removing ``curl`` with ``present=False`` on Ubuntu and
Alpine through the same family package manager and escalation tool; RedHat
keeps the base-provided ``curl`` for the same reason. The removal is
idempotent too, so a second deprovisioning run plans no change. This script
is responsible only for installing and removing supporting software, not for
undoing changes made by the example scripts. Each example undoes its own
host changes: it removes the files, directories, links and accounts it
created and reverses its own edits, flag changes and package installs.

The module is both importable (``from provision_files import provision_files``)
and a standalone program. Pass the inventory file with ``--inventory``
(``-i``) and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/files/provision_files.py --inventory inventory.json --present True
    uv run python examples/modules/files/provision_files.py --inventory inventory.json --present False

The basename is deliberately ``provision_files.py`` rather than
``provision.py`` or ``install.py``: the offline example harness imports every
example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper.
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

# Families the files examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# Families whose package managers provision/remove the supporting curl package.
# RedHat is excluded: rpm requires curl, so it ships in the base image and
# cannot be removed without breaking dnf/rpm.
PROVISIONED_FAMILIES = ("Ubuntu", "Alpine")

# The supporting tool the examples rely on: an HTTP client for files.download.
# ``tar`` is base software on every supported family (required by dpkg on
# Ubuntu, shipped in RedHat's base, BusyBox's applet on Alpine), so it is not
# provisioned or removed here. Module-level tuples keep the request kwargs
# hashable and identical in the prepare and apply phases.
UBUNTU_PACKAGES = ("curl",)
ALPINE_PACKAGES = ("curl",)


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
    """Build the parser shared by the files examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_files_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install curl on Ubuntu with ``apt.packages``."""
    yield op(
        apt.packages,
        name="Install curl",
        packages=UBUNTU_PACKAGES,
        sudo=True,
    )


def remove_files_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Remove curl on Ubuntu with ``apt.packages``."""
    yield op(
        apt.packages,
        name="Remove curl",
        packages=UBUNTU_PACKAGES,
        present=False,
        sudo=True,
    )


def install_files_alpine(host: Host) -> Generator[OperationRequest]:
    """Install curl on Alpine with ``apk.packages``.

    The request is flagged ``doas=True`` because stock Alpine has no ``sudo``
    and the driver runs the passwordless ``doas -n apk add`` its doas
    configuration allows.
    """
    yield op(
        apk.packages,
        name="Install curl",
        packages=ALPINE_PACKAGES,
        doas=True,
    )


def remove_files_alpine(host: Host) -> Generator[OperationRequest]:
    """Remove curl on Alpine with ``apk.packages``."""
    yield op(
        apk.packages,
        name="Remove curl",
        packages=ALPINE_PACKAGES,
        present=False,
        doas=True,
    )


# Each provisioned family's package install/remove deploy: its package manager,
# package set and escalator frozen into one request. RedHat is absent on
# purpose -- rpm requires curl, so it ships in the base image and stays put.
PACKAGE_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_files_ubuntu,
    "Alpine": install_files_alpine,
}

PACKAGE_DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_files_ubuntu,
    "Alpine": remove_files_alpine,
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


async def provision_files(inventory: list[dict[str, Any]]) -> None:
    """Install curl on every Ubuntu and Alpine host in the inventory.

    RedHat hosts are left alone because ``rpm`` requires ``curl`` (it ships in
    the base image), and entries of an unknown family are left alone entirely.
    Returns nothing and prints nothing -- it is a pure helper; the caller owns
    the output.
    """
    await _run_for_families(inventory, PACKAGE_PROVISIONERS)


async def deprovision_files(inventory: list[dict[str, Any]]) -> None:
    """Remove curl on every Ubuntu and Alpine host in the inventory.

    The mirror of :func:`provision_files`: RedHat hosts keep the base-provided
    ``curl`` that ``rpm`` requires, and unknown families are left alone
    entirely. Returns nothing and prints nothing.
    """
    await _run_for_families(inventory, PACKAGE_DEPROVISIONERS)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether curl should be present (True) or absent (False)",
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

    supported = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not supported:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in PROVISIONED_FAMILIES
    ]
    if not hosts:
        print(
            "\n== RedHat ships curl with rpm in its base image; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} curl on: "
        f"{', '.join(hosts)} =="
    )
    redhat = [
        entry["host"]
        for entry in inventory
        if entry.get("family") == "RedHat"
    ]
    if redhat:
        print(
            "== RedHat hosts left as found (curl ships with rpm): "
            f"{', '.join(redhat)} =="
        )
    try:
        if args.present:
            await provision_files(inventory)
        else:
            await deprovision_files(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== curl ready (host-side downloads run) ==")
    else:
        print("== curl removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
