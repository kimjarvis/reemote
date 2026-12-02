# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``incus.IncusNetworks`` fact from a real inventory.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. This example does not install or
initialize Incus: point it only at hosts where the login user can run ``incus``
and access the daemon. No family guard filters the inventory.

``IncusNetworks`` runs ``incus network list --format json`` and returns a mapping
from network name to the raw Incus record, including managed/unmanaged networks,
type, status, state, config, cluster locations and connected resources. Pass
``project`` to ``gather_fact`` to read a non-default project. Empty or malformed
JSON reads as an empty mapping; a missing ``incus`` executable raises
``CommandNotFoundError``.

Every connection is closed with ``aclose`` in a ``finally`` block, and each
host's result is printed in inventory order as JSON.

Run it with::

    uv run python examples/modules/incus/incus_incus_networks.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    IncusNetworks,
    InventoryError,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        networks = await gather_fact(hosts, IncusNetworks)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: incus.IncusNetworks ==")
        print(json.dumps(networks[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
