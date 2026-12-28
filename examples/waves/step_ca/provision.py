# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the Smallstep binaries via the ``step_ca.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/step_ca/provision_step_ca.py``. It accepts the same
``--inventory`` and ``--present`` parameters and prints the same user-facing
messages, but resolves the wave's ``present`` role variable and delegates the
per-host work to :func:`waves.step_ca.provision` through
:func:`reemote.run_waves`::

    uv run python examples/waves/step_ca/provision.py --inventory inventory.json --present True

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
from reemote.provision import step_ca

# Families the step_ca examples cover; an inventory entry of any other family
# is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
STEP_CA_PROVISION_ROLE = "step_ca.provision"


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
    """Build the parser shared by the step_ca examples for their inventory path."""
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
        step_ca.StepCaProvisionVars,
        STEP_CA_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_step_ca(inventory: list[dict[str, Any]]) -> None:
    """Install the pinned Smallstep binaries on every supported inventory host."""
    await run_waves(inventory, step_ca.provision(_resolved_vars(inventory, True)))


async def deprovision_step_ca(inventory: list[dict[str, Any]]) -> None:
    """Remove the Smallstep binaries and helper-installed curl on supported hosts."""
    await run_waves(inventory, step_ca.provision(_resolved_vars(inventory, False)))


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether Smallstep binaries should be present (True) or absent (False)",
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

    verb = "Provisioning" if args.present else "Deprovisioning"
    print(f"== {verb} Smallstep binaries on: {', '.join(hosts)} ==")
    try:
        if args.present:
            await provision_step_ca(inventory)
        else:
            await deprovision_step_ca(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== Smallstep binaries ready (step and step-ca run) ==")
    else:
        print("== Smallstep binaries removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
