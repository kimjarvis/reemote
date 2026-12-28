# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision SELinux tooling through the ``selinux.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/selinux/provision_selinux.py``. It accepts the same
``--inventory`` and ``--present`` parameters and prints the same user-facing
messages, but resolves the wave's ``present`` role variable and delegates the
per-host work to :func:`reemote.provision.selinux.provision` through
:func:`reemote.run_waves`::

    uv run python examples/waves/selinux/provision.py --inventory inventory.json --present True
    uv run python examples/waves/selinux/provision.py --inventory inventory.json --present False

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
from reemote.provision import selinux

# Families the selinux examples cover. SELinux tooling and enforcing policy
# live on the RedHat demo images; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("RedHat",)

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
SELINUX_PROVISION_ROLE = "selinux.provision"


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
    """Build the parser shared by the selinux examples for their inventory path."""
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
        selinux.SelinuxProvisionVars,
        SELINUX_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_selinux(inventory: list[dict[str, Any]]) -> None:
    """Install the SELinux tooling on every supported inventory host."""
    await run_waves(inventory, selinux.provision(_resolved_vars(inventory, True)))


async def deprovision_selinux(inventory: list[dict[str, Any]]) -> None:
    """Remove the SELinux tooling on every supported inventory host."""
    await run_waves(inventory, selinux.provision(_resolved_vars(inventory, False)))


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether SELinux tooling should be present (True) or absent (False)",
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
        print(f"\n== No host in the 'RedHat' family; nothing to {action} ==")
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} SELinux "
        f"tooling on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_selinux(inventory)
        else:
            await deprovision_selinux(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== SELinux tooling ready (semanage, sepolicy, checkmodule run on the host) ==")
    else:
        print(
            "== deprovision complete (provisioning-installed SELinux tooling "
            "removed where present) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
