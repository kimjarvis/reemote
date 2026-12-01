# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: create a ZFS snapshot and clone it on real SSH hosts.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. Point it only at machines with a
working ZFS pool and the ``zfs`` command; this example does not provision ZFS.

The branch-free deploy first ensures the source dataset, then its snapshot, then
a clone created with ``zfs.dataset(origin=...)``. Each operation reads the fact
that governs its own presence, so the second run is a no-op after the first has
created all three objects. Properties use tuple pairs to keep operation requests
hashable, and every mutation is elevated.

``main`` prints a dry-run plan followed by the real apply log. The dry run gathers
facts but sends no mutations. ``run`` closes every connection it opens; the pytest
suite injects ``SimulatedHost`` and never uses this transport.

Run it with::

    uv run python examples/modules/zfs/zfs_clone.py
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

SOURCE = "tank/reemote-example"
SNAPSHOT = SOURCE + "@reemote-clone"
CLONE = "tank/reemote-clone"
PROPERTIES = (("compression", "lz4"),)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the source, snapshot and clone without branching on host state."""
    yield op(
        zfs.dataset,
        name="Ensure clone source dataset",
        dataset_name=SOURCE,
        recursive=True,
        properties=PROPERTIES,
        sudo=True,
    )
    yield op(
        zfs.snapshot,
        name="Ensure clone source snapshot",
        snapshot_name=SNAPSHOT,
        sudo=True,
    )
    yield op(
        zfs.dataset,
        name="Ensure snapshot clone",
        dataset_name=CLONE,
        origin=SNAPSHOT,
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
