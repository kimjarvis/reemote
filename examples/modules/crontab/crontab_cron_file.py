# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure one system-cron entry with ``crontab.cron_file``.

The operation manages a file under ``/etc/cron.d`` and renders the required
user column between the schedule and command. This example ensures a root
backup job at 02:00 every day, then yields the same request again to show
idempotence: prepare plans both changes while the file is absent; apply
installs the first and reports the second as a no-op.

Writes use the spool-and-install pattern: an unprivileged scp stages the
complete file in ``/tmp`` and an elevated install copies it into place with
mode ``0644``. Unrelated entries, comments, and environment lines are kept.

The inventory is read from ``inventory.json`` in the current working directory.

Run it with::

    uv run python examples/modules/crontab/crontab_cron_file.py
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
    crontab,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the same root backup entry twice to demonstrate convergence."""
    yield op(
        crontab.cron_file,
        name="Nightly system backup",
        path="backup",
        command="/usr/local/bin/backup.sh",
        user="root",
        minute=0,
        hour=2,
        sudo=True,
    )
    yield op(
        crontab.cron_file,
        name="Re-ensure nightly system backup (no-op)",
        path="backup",
        command="/usr/local/bin/backup.sh",
        user="root",
        minute=0,
        hour=2,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
