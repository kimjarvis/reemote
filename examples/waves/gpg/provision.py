# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision GnuPG through the ``gpg.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/gpg/provision_gpg.py``. It accepts the same ``--inventory``
and ``--present`` parameters and prints the same user-facing messages, but
resolves the wave's ``present`` role variable and delegates the per-host work
to :func:`reemote.provision.gpg.provision` through :func:`reemote.run_waves`::

    uv run python examples/waves/gpg/provision.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. ``--present True`` installs the
family's own GnuPG package -- ``gnupg`` on Ubuntu and Alpine, ``gnupg2`` on
RedHat -- so every supported host has a working ``gpg`` client. ``--present
False`` removes only Alpine's package: Ubuntu and RedHat base images ship
GnuPG as part of their package-management toolchain and are left as found.
The sibling gpg examples undo their own host changes; this script only moves
the supporting software in and out.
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
from reemote.provision import gpg

# Families the gpg examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# Families whose GnuPG package the deprovision pass removes: only Alpine's
# package was installed by this helper, because Ubuntu and RedHat ship GnuPG
# in their base system (the wave leaves those hosts as found).
DEPROVISION_FAMILIES = ("Alpine",)

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
GPG_PROVISION_ROLE = "gpg.provision"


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


def _resolved_vars(inventory: list[dict[str, Any]], present: bool):
    """Resolve the wave's role variables with the CLI flag as the override."""
    return resolve_vars(
        gpg.GpgProvisionVars,
        GPG_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_gpg(inventory: list[dict[str, Any]]) -> None:
    """Install GnuPG on every supported inventory host."""
    await run_waves(inventory, gpg.provision(_resolved_vars(inventory, True)))


async def deprovision_gpg(inventory: list[dict[str, Any]]) -> None:
    """Remove the GnuPG package installed by :func:`provision_gpg`."""
    await run_waves(inventory, gpg.provision(_resolved_vars(inventory, False)))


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

    if args.present:
        hosts = [entry["host"] for entry in supported]
        left: list[str] = []
    else:
        hosts = [
            entry["host"]
            for entry in supported
            if entry.get("family") in DEPROVISION_FAMILIES
        ]
        left = [
            entry["host"]
            for entry in supported
            if entry.get("family") not in DEPROVISION_FAMILIES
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
