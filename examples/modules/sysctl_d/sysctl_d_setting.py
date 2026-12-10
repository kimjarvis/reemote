# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage one assignment with ``sysctl_d.setting``.

The real-SSH example validates ``inventory.json``, prints a dry-run plan and then
applies a branch-free deploy on **every** host. Requests carry the family's
escalator (``sudo=not doas, doas=doas``) rather than a ``when`` guard: installing
the drop-in and reloading kernel settings need root, and only the elevation tool
varies by family -- the Alpine demo host rides the driver's passwordless
``doas -n``. ``is_alpine`` reads **static** inventory data (``host.family``), so
the two phases take the same branch. The keyed edit reloads only the managed file
with ``sysctl -p``, an option BusyBox's ``sysctl`` applet does implement, so no
host has to be excluded. The offline pytest suite uses ``SimulatedHost`` instead.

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


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- only the choice of
    elevation tool.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Set one key and then prove the repeat request is unchanged."""
    doas = is_alpine(host)
    yield op(
        sysctl_d.setting,
        name="Set swappiness",
        file=PATH,
        key="vm.swappiness",
        value=10,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        sysctl_d.setting,
        name="Verify swappiness",
        file=PATH,
        key="vm.swappiness",
        value=10,
        sudo=not doas,
        doas=doas,
    )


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
