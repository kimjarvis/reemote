# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision ``networkctl`` through the ``systemd_networkd.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/systemd_networkd/provision_systemd_networkd.py``. It accepts
the same ``--inventory`` and ``--present`` parameters and prints the same
user-facing messages, but resolves the wave's ``present`` role variable and
delegates the per-host work to :func:`reemote.provision.systemd_networkd.provision`
through :func:`reemote.run_waves`::

    uv run python examples/waves/systemd_networkd/provision.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. Both directions are no-ops on Ubuntu,
where ``networkctl`` ships in the ``systemd`` package and that package stays
installed, so no host is contacted.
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
from reemote.provision import systemd_networkd

# Families the systemd_networkd examples cover; an inventory entry of any other
# family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu",)

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
SYSTEMD_NETWORKD_PROVISION_ROLE = "systemd_networkd.provision"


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
    """Build the parser shared by the systemd_networkd examples for their inventory path."""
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
        systemd_networkd.SystemdNetworkdProvisionVars,
        SYSTEMD_NETWORKD_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_systemd_networkd(inventory: list[dict[str, Any]]) -> None:
    """Confirm the ``networkctl`` client on every supported inventory host."""
    await run_waves(
        inventory,
        systemd_networkd.provision(_resolved_vars(inventory, True)),
    )


async def deprovision_systemd_networkd(inventory: list[dict[str, Any]]) -> None:
    """Leave Ubuntu's ``systemd`` package in place on every supported host."""
    await run_waves(
        inventory,
        systemd_networkd.provision(_resolved_vars(inventory, False)),
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether networkctl should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} networkctl on: "
        f"{', '.join(hosts)} =="
    )
    if args.present:
        print(
            "== No-op: networkctl ships in Ubuntu's systemd package and is "
            "already present; no host contacted =="
        )
    else:
        print(
            "== No-op: Ubuntu's systemd package stays installed "
            "(networkctl ships in it); no host contacted =="
        )
    try:
        if args.present:
            await provision_systemd_networkd(inventory)
        else:
            await deprovision_systemd_networkd(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== networkctl ready (``networkctl list`` runs on the host) ==")
    else:
        print("== networkctl teardown done (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
