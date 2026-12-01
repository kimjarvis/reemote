# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a ZFS snapshot and its properties on real SSH hosts.

Read and validate ``inventory.json`` before connecting. Its hosts must already
have ZFS and an existing pool; the example does not provision them or filter by
Linux distribution family.

``zfs.snapshot`` reads ``ZfsSnapshots``. A missing snapshot is created with ``zfs
snap``, an existing snapshot has differing properties updated with ``zfs set``,
and ``present=False`` destroys it. ``recursive=True`` snapshots child datasets.
Properties are hashable tuple pairs, with shorthand keywords taking precedence.

The deploy yields one elevated, branch-free request. ``main`` prints a dry-run
plan and the real apply log; ``run`` closes all connections it opens. Tests use
``SimulatedHost`` so no example ever contacts the real inventory during pytest.

Run it with::

    uv run python examples/modules/zfs/zfs_snapshot.py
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

SNAPSHOT = "tank/reemote-example@example"
PROPERTIES = (("com.example:description", "managed by reemote"),)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the example snapshot without branching on live state."""
    yield op(
        zfs.snapshot,
        name="Ensure example snapshot",
        snapshot_name=SNAPSHOT,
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
