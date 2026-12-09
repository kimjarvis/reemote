# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage one assignment with ``sysctl_d.setting``.

The real-SSH example validates ``inventory.json``, prints a dry-run plan and then
applies a branch-free deploy guarded by the static ``is_ubuntu_or_redhat``
predicate. The guard excludes Alpine because the ``sysctl_d`` drop-in lifecycle
reloads with ``sysctl --system``, which the BusyBox ``sysctl`` applet on Alpine
does not implement. Requests carry ``sudo=True`` because installing the drop-in
and reloading kernel settings need root (both Ubuntu and RedHat ship ``sudo``).
The offline pytest suite uses ``SimulatedHost`` instead.

The keyed edit preserves unrelated assignments and comments, replaces the first
active occurrence of the key, drops later duplicates and appends a missing key.
``present=False`` removes the key without touching other settings. Removing the
last assignment leaves an empty file; removing from an absent file is a no-op.
A changed edit is followed by ``sysctl -p <file>`` unless ``apply=False``.

**This changes root-owned configuration and live kernel settings. Use throwaway
hosts and review the plan before applying.**

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_setting.py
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
    """Set one key and then prove the repeat request is unchanged."""
    yield op(sysctl_d.setting, name="Set swappiness", file=PATH, key="vm.swappiness", value=10, sudo=True, when=is_ubuntu_or_redhat)
    yield op(sysctl_d.setting, name="Verify swappiness", file=PATH, key="vm.swappiness", value=10, sudo=True, when=is_ubuntu_or_redhat)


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
