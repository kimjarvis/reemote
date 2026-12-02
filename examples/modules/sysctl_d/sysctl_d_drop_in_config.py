# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``sysctl_d.SysctlDropInConfig`` from real RedHat hosts.

The script validates ``inventory.json``, materializes hosts, applies the static
``is_redhat`` guard and gathers one drop-in concurrently with ``gather_fact``.
It prints the parsed ``key -> string value`` mapping in inventory order and
closes every connection in ``finally``. The offline suite injects
``SimulatedHost`` and never connects.

Whole-line ``#``/``;`` comments and malformed rows are ignored. Inline ``#`` and
``;`` characters remain part of values, and the last duplicate assignment wins.
An absent file returns ``{}``. Compare this fact with ``SysctlEffective`` to
inspect configured-versus-runtime drift.

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_drop_in_config.py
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
    SysctlDropInConfig,
    gather_fact,
    validate_inventory,
)

CONFIG_PATH = "/etc/sysctl.d/50-network.conf"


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
        results = await gather_fact(hosts, SysctlDropInConfig, CONFIG_PATH)
    except (OSError, json.JSONDecodeError, InventoryError, CommandError, HostConnectionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: SysctlDropInConfig({CONFIG_PATH}) ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
