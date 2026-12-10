# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Prune unmanaged drop-ins with ``sysctl_d.prune``.

The real-SSH example validates ``inventory.json``, prints a dry-run plan and then
applies a branch-free deploy on **every** host. The request carries the family's
escalator (``sudo=not doas, doas=doas``) rather than a ``when`` guard -- pruning
touches root-owned files on every family, and ``is_alpine`` reads **static**
inventory data (``host.family``) so both phases choose the same tool. Removals are
followed by a whole-system reload, which no longer excludes BusyBox: the operation
probes which ``sysctl`` the host has and walks the drop-in directories with
``sysctl -p`` where ``sysctl --system`` is absent. The offline pytest suite injects
``SimulatedHost`` and never opens a network connection.

Pruning is destructive. This example deliberately uses the dedicated directory
``/etc/sysctl.d/reemote-example`` rather than the system drop-in directory, and
keeps one named file. ``keep`` contains absolute paths, matching
``SysctlDropInFiles``. Only direct ``*.conf`` children are candidates. Removals
are followed by the system reload unless ``apply=False``.

**Review the plan carefully: every drop-in outside the allowlist is removed.
Use dedicated hosts before trying this yourself.**

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_prune.py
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

DIRECTORY = "/etc/sysctl.d/reemote-example"
KEEP = (DIRECTORY + "/10-keep.conf",)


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
    """Prune only the example-owned directory."""
    doas = is_alpine(host)
    yield op(
        sysctl_d.prune,
        name="Prune example drop-ins",
        keep=KEEP,
        path=DIRECTORY,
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
