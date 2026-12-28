# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the openrc module through the ``openrc.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/openrc/provision_openrc.py``. It accepts the same
``--inventory`` and ``--present`` parameters and prints the same user-facing
messages, but resolves the wave's ``present`` role variable and delegates the
per-host work to :func:`reemote.provision.openrc.provision` through
:func:`reemote.run_waves`. Both directions are explicit no-ops because OpenRC
ships with Alpine, so no host is contacted and nothing is changed::

    uv run python examples/waves/openrc/provision.py --inventory inventory.json --present True

Use ``--present False`` to deprovision (also a no-op).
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
from reemote.provision import openrc

# Families the openrc examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Alpine",)

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
OPENRC_PROVISION_ROLE = "openrc.provision"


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
    """Build the parser shared by the openrc examples for their inventory path."""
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
        openrc.OpenrcProvisionVars,
        OPENRC_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_openrc(inventory: list[dict[str, Any]]) -> None:
    """No-op: OpenRC ships with Alpine, so there is no supporting software."""
    await run_waves(inventory, openrc.provision(_resolved_vars(inventory, True)))


async def deprovision_openrc(inventory: list[dict[str, Any]]) -> None:
    """No-op: there is no supporting software installed by this helper."""
    await run_waves(inventory, openrc.provision(_resolved_vars(inventory, False)))


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether openrc should be present (True) or absent (False)",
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
            "\n== No host in the 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} openrc on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_openrc(inventory)
        else:
            await deprovision_openrc(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== OpenRC ships with Alpine; no supporting software to install (no-op) =="
        )
    else:
        print(
            "== OpenRC ships with Alpine; "
            "no supporting software to uninstall (no-op) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
