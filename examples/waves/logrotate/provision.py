# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision logrotate through the ``logrotate.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/logrotate/provision_logrotate.py``. It accepts the same
``--inventory`` and ``--present`` parameters and prints the same user-facing
messages, but resolves the wave's ``present`` role variable and delegates the
per-host work to :func:`reemote.provision.logrotate.provision` through
:func:`reemote.run_waves`::

    uv run python examples/waves/logrotate/provision.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. ``--present True`` installs the
``logrotate`` package on every supported host -- Ubuntu's deb, Enterprise
Linux's RPM, Alpine's community apk -- so the module's rule/validate/rotate/
service examples find the binary, the main ``/etc/logrotate.conf`` and, on
systemd families, the ``logrotate.timer`` unit. ``--present False`` removes it
again, purging the Ubuntu deb's config tree with it. The sibling logrotate
examples undo their own host changes; this script only moves the supporting
software in and out.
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
from reemote.provision import logrotate

# Families the logrotate examples cover; an inventory entry of any other family
# is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
LOGROTATE_PROVISION_ROLE = "logrotate.provision"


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
    """Build the parser shared by the logrotate examples for their inventory path."""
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
        logrotate.LogrotateProvisionVars,
        LOGROTATE_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_logrotate(inventory: list[dict[str, Any]]) -> None:
    """Install logrotate on every supported inventory host."""
    await run_waves(inventory, logrotate.provision(_resolved_vars(inventory, True)))


async def deprovision_logrotate(inventory: list[dict[str, Any]]) -> None:
    """Remove logrotate on every supported inventory host."""
    await run_waves(inventory, logrotate.provision(_resolved_vars(inventory, False)))


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether logrotate should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} logrotate on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_logrotate(inventory)
        else:
            await deprovision_logrotate(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== logrotate ready (logrotate rule/validate/rotate/service run) =="
        )
    else:
        print("== logrotate removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
