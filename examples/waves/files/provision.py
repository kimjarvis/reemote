# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision curl for the files examples through the ``files.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/files/provision_files.py``. It accepts the same
``--inventory`` and ``--present`` parameters and prints the same user-facing
messages, but resolves the wave's ``present`` role variable and delegates the
per-host work to :func:`reemote.waves.files.provision` through
:func:`reemote.run_waves`::

    uv run python examples/waves/files/provision.py --inventory inventory.json --present True

Use ``--present False`` to deprovision.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.waves import files

# Families the files examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# Families whose package managers provision/remove the supporting curl package.
# RedHat is excluded: rpm requires curl, so it ships in the base image and
# cannot be removed without breaking dnf/rpm.
PROVISIONED_FAMILIES = ("Ubuntu", "Alpine")

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
FILES_PROVISION_ROLE = "files.provision"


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


def _resolved_vars(inventory: list[dict[str, Any]], present: bool):
    """Resolve the wave's role variables with the CLI flag as the override."""
    return resolve_vars(
        files.FilesProvisionVars,
        FILES_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_files(inventory: list[dict[str, Any]]) -> None:
    """Install curl on every Ubuntu and Alpine host in the inventory."""
    await run_waves(inventory, files.provision(_resolved_vars(inventory, True)))


async def deprovision_files(inventory: list[dict[str, Any]]) -> None:
    """Remove curl on every Ubuntu and Alpine host in the inventory."""
    await run_waves(inventory, files.provision(_resolved_vars(inventory, False)))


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
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== curl ready (host-side downloads run) ==")
    else:
        print("== curl removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
