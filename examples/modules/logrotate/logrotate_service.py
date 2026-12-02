# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure the logrotate systemd timer is running and enabled.

The inventory is read from ``inventory.json`` in the current working directory.
The branch-free deploy requests the timer twice, so the apply log shows any
required start/enable commands followed by a no-op. This operation is systemd
only; Alpine and other non-systemd hosts should manage their existing cron or
OpenRC job through the corresponding module. Privileged execution uses sudo on
ordinary hosts and doas on Alpine.

Run it with::

    uv run python examples/modules/logrotate/logrotate_service.py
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
    logrotate,
    op,
    run,
    validate_inventory,
)


def deploy(host: Host) -> Generator[OperationRequest]:
    for label in ("Ensure logrotate timer", "Ensure logrotate timer (again)"):
        yield op(
            logrotate.service,
            name=label,
            running=True,
            enabled=True,
            sudo=host.family != "Alpine",
            doas=host.family == "Alpine",
        )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, report, _ = await run(inventory, deploy, dry=True)
        print(format_plan(plans))
        assert report is None
        _, report, _ = await run(inventory, deploy)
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
