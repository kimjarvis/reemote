# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the Go toolchain through the ``go.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/go/provision_go.py``. It accepts the same ``--inventory``
and ``--present`` parameters and prints the same user-facing messages, but
resolves the wave's ``present`` role variable and delegates the per-host work
to :func:`reemote.provision.go.provision` through :func:`reemote.run_waves`::

    uv run python examples/waves/go/provision.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. ``--present True`` installs the
family's own Go package -- ``golang-go`` on Ubuntu, ``golang`` on RedHat,
``go`` on Alpine -- each of which puts ``/usr/bin/go`` on the PATH; the sibling
go examples undo their own host changes, this script only moves the supporting
toolchain in and out.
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
from reemote.provision import go

# Families the go examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
GO_PROVISION_ROLE = "go.provision"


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


def _resolved_vars(inventory: list[dict[str, Any]], present: bool):
    """Resolve the wave's role variables with the CLI flag as the override."""
    return resolve_vars(
        go.GoProvisionVars,
        GO_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_go(inventory: list[dict[str, Any]]) -> None:
    """Install the Go toolchain on every supported inventory host."""
    await run_waves(inventory, go.provision(_resolved_vars(inventory, True)))


async def deprovision_go(inventory: list[dict[str, Any]]) -> None:
    """Remove the Go toolchain on every supported inventory host."""
    await run_waves(inventory, go.provision(_resolved_vars(inventory, False)))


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
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== go ready (go version runs on the host) ==")
    else:
        print("== go removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
