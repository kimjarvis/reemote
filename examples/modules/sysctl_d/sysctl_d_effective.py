# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``sysctl_d.SysctlEffective`` from real RedHat hosts.

The script validates ``inventory.json``, materializes hosts, filters them with
the static ``is_redhat`` predicate and fans the read-only fact out with
``gather_fact``. Every connection closes in ``finally``; the pytest suite uses
``SimulatedHost`` and never opens a network connection.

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


def is_redhat(host: Host) -> bool:
    """Read only static inventory data in the ``when`` guard."""
    return host.family == "RedHat"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if not is_redhat(host)]
        if skipped:
            print("== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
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
