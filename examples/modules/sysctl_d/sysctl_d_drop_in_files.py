# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``sysctl_d.SysctlDropInFiles`` from real RedHat hosts.

The script reads and validates ``inventory.json``, materializes hosts through
``Host.from_inventory``, filters them with the static ``is_redhat`` predicate and
fans the read-only fact out with ``gather_fact``. Results print in inventory
order as JSON. Every connection is closed in ``finally``; the pytest suite uses
``SimulatedHost`` instead and never opens a network connection.

Only direct ``*.conf`` children are listed, sorted by path. Missing directories
and non-configuration files contribute no entries. Use this fact to inspect the
allowlist consumed by ``sysctl_d.prune``.

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_drop_in_files.py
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
    SysctlDropInFiles,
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
        results = await gather_fact(hosts, SysctlDropInFiles)
    except (OSError, json.JSONDecodeError, InventoryError, CommandError, HostConnectionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: SysctlDropInFiles ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
