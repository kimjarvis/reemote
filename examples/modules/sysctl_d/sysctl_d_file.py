# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a whole sysctl.d drop-in with ``sysctl_d.file``.

This real-SSH example reads and validates ``inventory.json``, builds a sync,
branch-free deploy and runs prepare (``dry=True``) before apply. Every request
runs on **every** host and carries the family's escalator (``sudo=not doas,
doas=doas``) rather than a ``when`` guard -- only the elevation tool varies, since
the Alpine demo host ships no ``sudo`` binary and rides the driver's passwordless
``doas -n``. ``is_alpine`` reads **static** inventory data (``host.family``), so
the prepare and apply phases reach the same choice. The offline pytest suite
injects ``SimulatedHost`` and never connects.

``settings`` is a tuple of pairs, not a dict, because ``op()`` arguments must be
hashable. The operation compares parsed assignments: comments and order alone
do not cause a rewrite, while extra or stale assignments do. A changed write
spools text through an unprivileged transfer, installs it root-owned and applies
only that file with ``sysctl -p``. ``apply=False`` defers runtime changes;
``present=False`` removes the file and reloads the system -- ``sysctl --system``
where procps provides it, otherwise a ``sysctl -p`` walk of the drop-in
directories, which is why a BusyBox host needs no guard.

The same request is yielded twice: prepare plans both as changes, while apply
writes once and reports the second as unchanged with a fresh fact cache.

**This changes root-owned configuration and live kernel settings. Use throwaway
hosts and review the plan before applying.**

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_file.py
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
SETTINGS = (("vm.swappiness", 10), ("net.ipv4.ip_forward", 1))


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
    """Write the file twice to demonstrate per-step idempotence."""
    doas = is_alpine(host)
    yield op(
        sysctl_d.file,
        name="Install drop-in",
        path=PATH,
        settings=SETTINGS,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        sysctl_d.file,
        name="Verify drop-in",
        path=PATH,
        settings=SETTINGS,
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
