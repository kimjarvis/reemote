# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision supporting software for the role examples.

This is a *usage* example, not part of the library. The role runners under
``examples/roles/`` each drive one library role through ``run_waves`` -- a
``dry=True`` preview, then the real apply -- and the role's own body installs
the packages and files it needs with the target family's package manager and
init system. There is no extra tool, runtime, package or daemon to install
before the examples can run; ``reemote[templates]`` is a control-side Python
extra, not host software. The other scripts in this directory therefore assume
the base system is already present on their hosts and do not call this script;
they only import utility functions such as :func:`inventory_parser` from here.

The script still exists as the directory's standalone prerequisite and
teardown program so the workflow is uniform across example directories. Both
directions are explicit no-ops: ``--present True`` reports that there is
nothing to install, and ``--present False`` reports that there is nothing to
uninstall. Neither half opens an SSH connection or changes a host. Each runner
undoes the host changes its role made -- through the role's teardown pass or
its absent direction -- so this script owns only the supporting software.

The module is both importable (``from provision_roles import inventory_parser``)
and a standalone program. Pass the inventory file with ``--inventory``
(``-i``) and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/roles/provision_roles.py --inventory inventory.json --present True

Use ``--present False`` to deprovision (also an explicit no-op). The basename
is deliberately ``provision_roles.py`` rather than ``install.py`` or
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

# Families the role examples cover: the corpus targets Ubuntu, RedHat and
# Alpine (each role guards its own target families); an inventory entry of
# any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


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
    """Build the parser shared by the role examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


async def provision_roles(inventory: list[dict[str, Any]]) -> None:
    """No-op: the role examples need no supporting software.

    Entries of an unknown family are left alone entirely. Even a matching
    host is not contacted: each role installs its own task list, so there is
    nothing to install and no host state to change. Kept as an explicit
    helper so the caller has the same two-half shape as every other
    directory's provisioner.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return


async def deprovision_roles(inventory: list[dict[str, Any]]) -> None:
    """No-op: there is no supporting software installed by this helper to remove.

    Each runner hands its host back through the role's teardown or absent
    direction, and this half leaves every host untouched.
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
        help="whether supporting software should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} "
        f"roles on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_roles(inventory)
        else:
            await deprovision_roles(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== The role examples need no supporting software; "
            "nothing to install (no-op) =="
        )
        print("== roles ready ==")
    else:
        print(
            "== No supporting software was installed by this helper; "
            "nothing to uninstall (no-op) =="
        )
        print("== roles teardown done ==")


if __name__ == "__main__":
    asyncio.run(main())
