# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Incus through the ``incus.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/incus/provision_incus.py``. It accepts the same
``--inventory``, ``--present`` and ``--reboot-if-needed`` parameters and prints
the same user-facing messages, but resolves the wave's role variables and
delegates the per-host work to :func:`reemote.provision.incus.provision` through
:func:`reemote.run_waves`::

    uv run python examples/waves/incus/provision.py --inventory inventory.json --present True

Use ``--present False`` to deprovision Incus again. ``--reboot-if-needed``
(valid only with ``--present True``) opts into the capability-gated Alpine
kernel reboot: a bridge-blocked host whose installed kernel module tree
carries the bridge module the running kernel lacks regenerates that kernel's
initramfs, reboots, waits for SSH and a changed boot ID, then loads
``modprobe bridge``.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    ConnectionTimeoutError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.provision import incus

# Families the incus examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
INCUS_PROVISION_ROLE = "incus.provision"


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
    """Build the parser shared by the incus examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def _resolved_vars(
    inventory: list[dict[str, Any]],
    present: bool,
    reboot_if_needed: bool = False,
):
    """Resolve the wave's role variables with the CLI flags as overrides."""
    return resolve_vars(
        incus.IncusProvisionVars,
        INCUS_PROVISION_ROLE,
        inventory,
        overrides={"present": present, "reboot_if_needed": reboot_if_needed},
    )


async def provision_incus(
    inventory: list[dict[str, Any]], *, reboot_if_needed: bool = False
) -> None:
    """Install, start and initialize Incus on every supported inventory host."""
    await run_waves(
        inventory,
        incus.provision(
            _resolved_vars(inventory, True, reboot_if_needed=reboot_if_needed)
        ),
    )


async def deprovision_incus(inventory: list[dict[str, Any]]) -> None:
    """Remove Incus and the state the helper created on supported inventory hosts."""
    await run_waves(inventory, incus.provision(_resolved_vars(inventory, False)))


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether incus should be present (True) or absent (False)",
    )
    parser.add_argument(
        "--reboot-if-needed",
        action="store_true",
        help=(
            "reboot Alpine hosts whose running kernel lacks a bridge module"
            " present in another installed kernel module tree"
        ),
    )
    args = parser.parse_args(argv)
    if args.reboot_if_needed and not args.present:
        parser.error("--reboot-if-needed requires --present True")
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} incus on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_incus(inventory, reboot_if_needed=args.reboot_if_needed)
        else:
            await deprovision_incus(inventory)
    except (
        CommandError,
        ConnectionTimeoutError,
        HostConnectionError,
        PrivilegeError,
        TimeoutError,
    ) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== Incus ready (the daemon is up, initialized and socket-accessible) ==")
    else:
        print("== incus removed (Incus packages, configuration and state cleaned) ==")


if __name__ == "__main__":
    asyncio.run(main())
