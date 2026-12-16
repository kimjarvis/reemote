# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision supporting software for the apk examples.

This is a *usage* example, not part of the library. The supporting software
the ``apk`` module drives is the ``apk`` command itself, and that ships with
every Alpine system: there is no extra tool, runtime, package or daemon to
install before the examples can run. The other scripts in this directory
therefore assume ``apk`` is already present on their hosts and do not call
this script; they only import utility functions such as
:func:`inventory_parser` from here.

The script still exists as the directory's standalone prerequisite and
teardown program so the workflow is uniform across modules. Both directions
are explicit no-ops: ``--present True`` reports that there is nothing to
install, and ``--present False`` reports that there is nothing to uninstall.
Neither half opens an SSH connection or changes a host. The examples
themselves undo the host changes they make -- removing packages they
installed, releasing holds they wrote, removing virtual groups they created
and taking repository lines back -- while ``apk_upgrade.py`` upgrades the
whole system and cannot restore prior package versions, and
``apk_autoremove.py`` purges pre-existing orphaned packages that cannot be
reinstalled from the example's own state.

The module is both importable (``from provision_apk import inventory_parser``)
and a standalone program. Pass the inventory file with ``--inventory``
(``-i``) and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/apk/provision_apk.py --inventory inventory.json --present True

Use ``--present False`` to deprovision (also an explicit no-op). The basename
is deliberately ``provision_apk.py`` rather than ``install.py`` or
``provision.py``: other example directories already own those module names,
and the offline example harness imports every example in one process, where
a reused basename would resolve ``from ... import`` against the wrong
directory's cached helper.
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
    validate_inventory,
)

# Families the apk examples cover; an inventory entry of any other family is
# left alone entirely, matching the examples' is_alpine guard.
SUPPORTED_FAMILIES = ("Alpine",)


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
    """Build the parser shared by the apk examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


async def provision_apk(inventory: list[dict[str, Any]]) -> None:
    """No-op: ``apk`` ships with Alpine, so there is no supporting software.

    Entries of an unknown family are left alone entirely. Even a matching
    host is not contacted: the package manager the module drives is part of
    the base system, so there is nothing to install and no host state to
    change. Kept as an explicit helper so the caller has the same two-half
    shape as every other module's provisioner.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return


async def deprovision_apk(inventory: list[dict[str, Any]]) -> None:
    """No-op: there is no supporting software installed by this helper to remove.

    ``apk`` is part of Alpine and is never uninstalled; the example scripts
    clean up their own artifacts, and this half leaves every host untouched.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether apk should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} apk on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_apk(inventory)
        else:
            await deprovision_apk(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== apk ships with Alpine; no supporting software to install (no-op) ==")
    else:
        print("== apk ships with Alpine; no supporting software to uninstall (no-op) ==")


if __name__ == "__main__":
    asyncio.run(main())
