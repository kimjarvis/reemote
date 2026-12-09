# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``sysctl_d.SysctlEffective`` from real hosts of every family.

The script validates ``inventory.json``, materializes hosts and fans the
read-only fact out with ``gather_fact`` -- ``sysctl -a`` runs on every family
(``procps``/``procps-ng`` and BusyBox alike), so the read needs no ``when``
guard and no host is skipped. Every connection closes in ``finally``; the pytest
suite uses ``SimulatedHost`` and never opens a network connection.

Unlike the parsed drop-in fact, this fact reports live kernel values as strings,
without integer coercion. ``sysctl -a`` runs with stderr discarded and its exit
status swallowed, so unavailable keys simply do not appear. Compare the result
with ``SysctlDropInConfig`` to detect runtime drift, and use
``sysctl_d.reload(file=...)`` or ``sysctl_d.reload()`` to repair it.

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_effective.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    SysctlEffective,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, SysctlEffective)
    except (OSError, json.JSONDecodeError, InventoryError, CommandError, HostConnectionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: SysctlEffective ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
