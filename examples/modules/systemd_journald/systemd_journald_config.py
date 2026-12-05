# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a journald drop-in with ``systemd_journald.config``.

The deploy yields the same request twice. Prepare plans both requests from the
pre-deployment state; apply writes and restarts journald on the first request and
reports the second as a no-op after reading the installed file back.

``settings`` is a tuple of ``(key, value)`` pairs because operation arguments must
be hashable. The operation replaces the complete drop-in, so settings omitted from
the tuple are removed rather than preserved. Writes use an unprivileged spool
transfer followed by an elevated install, and the request is flagged ``sudo=True``.

The inventory is read from ``inventory.json`` in the current working directory
and validated. The offline pytest suite imports the script and builds its
request but never connects.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_config.py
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

SETTINGS = (
    ("SystemMaxUse", "1G"),
    ("MaxRetentionSec", "30day"),
    ("Compress", True),
    ("ForwardToSyslog", False),
)


def is_systemd(host: Host) -> bool:
    """Skip hosts that do not run systemd."""
    return host.family != "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request the same complete drop-in twice to show convergence."""
    yield op(
        systemd_journald.config,
        name="Configure journald retention and compression",
        settings=SETTINGS,
        sudo=True,
        when=is_systemd,
    )
    yield op(
        systemd_journald.config,
        name="Reconfigure journald (no-op)",
        settings=SETTINGS,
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
