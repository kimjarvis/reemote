# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: create a classic LXC container snapshot.

The inventory is read from ``inventory.json`` in the current working directory
and validated before deployment. The container ``web-01`` must already exist.
Snapshot creation is stateless because ``lxc-snapshot`` generates the snapshot
name: every deployment runs ``lxc-snapshot -n web-01``. Use ``present=False``
with an explicit ``snapshot_name`` for idempotent deletion.

Classic LXC must already be installed and usable on every target. The request
rides under ``sudo=True`` because snapshots need host privilege. ``run`` closes
the connections it opens.

Run it with::

    uv run python examples/modules/lxc/lxc_snapshot.py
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
    lxc,
    op,
    run,
    validate_inventory,
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create one automatically named snapshot of the demo container."""
    yield op(
        lxc.snapshot,
        name="Snapshot web-01",
        container_name="web-01",
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, report, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
