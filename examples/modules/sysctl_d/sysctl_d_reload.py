# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reload sysctl configuration with ``sysctl_d.reload``.

The example validates ``inventory.json``, prints a dry-run plan and applies a
branch-free deploy on hosts selected by the static ``is_ubuntu_or_redhat`` guard.
The guard excludes Alpine because the ``sysctl_d`` reload family leans on
``sysctl --system`` (the ``file=None`` form noted below shows it), which BusyBox's
``sysctl`` applet does not implement. Each request is flagged ``sudo=True``. The
offline pytest suite injects ``SimulatedHost`` and never opens a network
connection.

This operation is intentionally stateless: it always yields a reload command.
With ``file=/etc/sysctl.d/50-network.conf`` it runs ``sysctl -p <file>`` and
touches only that file's assignments. With the default ``file=None`` it runs
``sysctl --system``, applying all standard drop-ins in precedence order. Use the
scoped form for routine convergence; reserve the system form for an intentional
fleet-wide refresh.

**This changes live kernel settings. Use throwaway hosts and review the plan
before applying.**

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_reload.py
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
    sysctl_d,
    validate_inventory,
)

PATH = "/etc/sysctl.d/50-network.conf"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Read only static inventory data in the ``when`` guard."""
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Reload the scoped drop-in, not unrelated host configuration."""
    yield op(sysctl_d.reload, name="Reload network drop-in", file=PATH, sudo=True, when=is_ubuntu_or_redhat)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        _, report, _ = await run(inventory, deploy)
        assert report is not None
        print("\n== Run log (apply phase) ==")
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError, CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
