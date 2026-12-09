# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reload sysctl configuration with ``sysctl_d.reload``.

The example validates ``inventory.json``, prints a dry-run plan and applies a
branch-free deploy on **every** host. Each request carries the family's escalator
(``sudo=not doas, doas=doas``) rather than a ``when`` guard: a reload needs root on
every family, and the Alpine demo host rides the driver's passwordless ``doas -n``.
``is_alpine`` reads **static** inventory data (``host.family``), so both phases
choose the same tool. The whole-system form needs no exclusion either: the
operation probes whether ``sysctl`` is the BusyBox applet and renders the same
precedence as a ``sysctl -p`` walk where ``sysctl --system`` is missing. The
offline pytest suite injects ``SimulatedHost`` and never opens a network
connection.

This operation is intentionally stateless: it always yields a reload command.
With ``file=/etc/sysctl.d/50-network.conf`` it runs ``sysctl -p <file>`` and
touches only that file's assignments. With the default ``file=None`` it runs
``sysctl --system``, applying all standard drop-ins in precedence order (on a
BusyBox host, the equivalent ``sysctl -p`` walk). Use the scoped form for routine
convergence; reserve the system form for an intentional fleet-wide refresh.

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
    """Reload the scoped drop-in, not unrelated host configuration."""
    doas = is_alpine(host)
    yield op(
        sysctl_d.reload,
        name="Reload network drop-in",
        file=PATH,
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
