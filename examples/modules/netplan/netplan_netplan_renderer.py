# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``netplan.NetplanRenderer`` fact on a real Ubuntu host.

The script reads and validates ``inventory.json``, materializes its entries
with ``Host.from_inventory``, filters to the ``"Ubuntu"`` family and gathers the
active renderer concurrently with ``gather_fact``. The fact is read-only and
raises nothing on a refusal: like ``NetplanConfig`` it probes
``netplan get network.renderer || sudo -n netplan get network.renderer`` and
re-reads through the inventory-selected escalation tool when the ``0600`` config
files leave the login user with a denial.

The renderer is the one netplan scalar worth reading before touching a host: a
``networkd`` box (server Ubuntu) and a ``NetworkManager`` box (desktop Ubuntu)
behave very differently once a configuration is applied, so the companion
``netplan_apply.py`` example reads this before it applies anything. A host that
sets no renderer answers ``None`` -- netplan then defaults to ``networkd`` on
its own, and the fact reports configuration, not guesses.

Edit ``inventory.json`` to target your own machines before running this example.
Every opened connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/netplan/netplan_netplan_renderer.py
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
    NetplanRenderer,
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

        renderers = await gather_fact(hosts, NetplanRenderer)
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
        print(f"== {host.name}: netplan.NetplanRenderer ==")
        print(renderers[host.name] or "(no renderer configured)")


if __name__ == "__main__":
    asyncio.run(main())
