# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable persistent journal storage with ``systemd_journald.persistent``.

The operation reconciles ``/var/log/journal`` to ``root:systemd-journal`` mode
``2755``, manages a dedicated ``Storage=persistent`` drop-in, restarts journald
when that configuration changes, and flushes runtime logs into persistent storage.
A repeated request is a no-op once the dedicated drop-in, directory metadata and
effective storage setting are correct. A later drop-in that overrides the managed
`Storage=` value raises `ValueError` so the conflict is visible rather than silent.

This changes system logging state and removes no existing files when enabled.
Flag the request ``sudo=True`` because the directory, drop-in and service mutation
all require root. The inventory is read from ``inventory.json`` in the current
working directory and validated; the offline pytest suite never connects.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_persistent.py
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
    systemd_journald,
    validate_inventory,
)


def is_systemd(host: Host) -> bool:
    """Skip hosts that do not run systemd."""
    return host.family != "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable persistent storage twice to show convergence."""
    yield op(
        systemd_journald.persistent,
        name="Enable persistent journal storage",
        enabled=True,
        sudo=True,
        when=is_systemd,
    )
    yield op(
        systemd_journald.persistent,
        name="Re-enable persistent journal storage (no-op)",
        enabled=True,
        sudo=True,
        when=is_systemd,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        _, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
