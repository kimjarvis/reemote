# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Prune archived journals with ``systemd_journald.vacuum``.

The example requests a 500 MiB ceiling. ``vacuum`` reads ``JournaldDiskUsage`` and
skips the command when current usage is already within that limit; otherwise it
runs ``journalctl --vacuum-size=500M``. Age and count limits are also accepted,
but unlike the size limit they are stateless because the module exposes no archive
inventory fact.

Vacuuming deletes eligible archived journal files and requires root, so the request
is flagged ``sudo=True``. The inventory is read from ``inventory.json`` in the
current working directory and validated; review the dry-run plan first. The
offline pytest suite never connects.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_vacuum.py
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
    """Vacuum only when disk usage exceeds the requested ceiling."""
    yield op(
        systemd_journald.vacuum,
        name="Trim journald logs above 500M",
        size="500M",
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
