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

The elevation is family-aware, with no ``when`` guard: a stock Alpine image
ships no ``sudo`` at all -- only a passwordless ``doas`` -- so a hard-coded
``sudo=True`` would die on the first elevated read there. Each request
instead spreads ``privilege_kwargs(host.family)`` from the table below, the
spelling ``files_download_url.py`` establishes, and the fact reads and the
install inside the operation ride the request's own escalation.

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

# The escalation tool per OS family: the read-back and the install need root,
# but a stock Alpine image ships no sudo at all, only a passwordless doas, so
# the sudo-only spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the same root backup entry twice to demonstrate convergence."""
    become = privilege_kwargs(host.family)
    yield op(
        crontab.cron_file,
        name="Nightly system backup",
        path="backup",
        command="/usr/local/bin/backup.sh",
        user="root",
        minute=0,
        hour=2,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Re-ensure nightly system backup (no-op)",
        path="backup",
        command="/usr/local/bin/backup.sh",
        user="root",
        minute=0,
        hour=2,
        **become,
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
