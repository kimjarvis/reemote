# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Prune unmanaged drop-ins with ``sysctl_d.prune``.

The real-SSH example validates ``inventory.json``, prints a dry-run plan and then
applies a branch-free deploy selected by the static ``is_ubuntu_or_redhat``
predicate. The guard excludes Alpine because removals reload with
``sysctl --system``, which BusyBox's ``sysctl`` applet does not implement.
Requests carry ``sudo=True``. The offline pytest suite injects ``SimulatedHost``
and never opens a network connection.

Pruning is destructive. This example deliberately uses the dedicated directory
``/etc/sysctl.d/reemote-example`` rather than the system drop-in directory, and
keeps one named file. ``keep`` contains absolute paths, matching
``SysctlDropInFiles``. Only direct ``*.conf`` children are candidates. Removals
are followed by ``sysctl --system`` unless ``apply=False``.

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


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Read only static inventory data in the ``when`` guard."""
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Prune only the example-owned directory."""
    yield op(sysctl_d.prune, name="Prune example drop-ins", keep=KEEP, path=DIRECTORY, sudo=True, when=is_ubuntu_or_redhat)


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
