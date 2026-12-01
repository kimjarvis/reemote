# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``netplan.NetplanConfig`` fact on a real Ubuntu host.

The script reads and validates ``inventory.json``, materializes its entries
with ``Host.from_inventory``, filters to the ``"Ubuntu"`` family (netplan is
Ubuntu's own network configuration generator, so a host without it has nothing
to report) and gathers the fact concurrently with ``gather_fact``. Two gathers
are made: the whole merged document, and one dotted key path
(``network.version``), which is the same lookup the ``netplan get <key>`` CLI
accepts.

The fact is read-only. Because ``/etc/netplan`` holds ``0600`` root-owned
files, the elevation is built into the fact rather than asked for by the
caller: the cheap ``netplan get || sudo -n netplan get`` probe runs first and a
refusal re-reads through the escalation tool the inventory selects. The answer
is the merged YAML *text* -- upstream ``netplan get`` speaks no JSON -- or
``None`` for a host with no readable netplan configuration.

Edit ``inventory.json`` to target your own machines before running this example.
Every opened connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/netplan/netplan_netplan_config.py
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
    NetplanConfig,
    gather_fact,
    validate_inventory,
)


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family."""
    return host.family == "Ubuntu"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_ubuntu): " + ", ".join(skipped) + " ==")

        configs = await gather_fact(hosts, NetplanConfig)
        # The same fact answers a dotted key path, exactly as the CLI does.
        versions = await gather_fact(hosts, NetplanConfig, "network.version")
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: netplan.NetplanConfig ==")
        print(configs[host.name] or "(no readable netplan configuration)")
        print(f"== {host.name}: netplan.NetplanConfig('network.version') ==")
        print(versions[host.name] or "(key not set)")


if __name__ == "__main__":
    asyncio.run(main())
