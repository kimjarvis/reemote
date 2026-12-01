# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a ZFS filesystem and its properties on real SSH hosts.

Load and validate ``inventory.json`` before connecting, and target only machines
where ZFS and an existing pool are available. No family guard is applied because
ZFS availability is not a Linux distribution-family property.

``zfs.filesystem`` is the dataset operation without volume-creation options. It
creates a missing filesystem, sets only properties whose raw string values differ,
and destroys it with ``present=False``. ``recursive=True`` creates parent datasets
or removes child datasets. Properties use hashable tuple pairs; shorthand keywords
override matching mapping entries.

The deploy yields one elevated, branch-free request. ``main`` prints a dry-run
plan followed by the real apply log. ``run`` closes its connections, and tests
exercise the same API offline with ``SimulatedHost`` rather than SSH.

Run it with::

    uv run python examples/modules/zfs/zfs_filesystem.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
    zfs,
)

FILESYSTEM = "tank/reemote-example"
PROPERTIES = (("compression", "lz4"), ("atime", "off"))


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the example filesystem without branching on live state."""
    yield op(
        zfs.filesystem,
        name="Ensure example filesystem",
        fs_name=FILESYSTEM,
        recursive=True,
        properties=PROPERTIES,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        plans, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
