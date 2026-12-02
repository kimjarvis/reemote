# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``caddy.CaddyServiceState`` from hosts in ``inventory.json``.

The Caddy-specific fact delegates to the shared systemd active-state fact after
normalizing the unit name. Print each host's state in inventory order and close
all connections in a finally block.

Run it with::

    uv run python examples/modules/caddy/caddy_service_state.py
"""

import asyncio
import json
from pathlib import Path

from reemote import CaddyServiceState, Host, gather_fact, validate_inventory


async def main() -> None:
    hosts = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, CaddyServiceState)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(json.dumps({host.name: results[host.name]}))


if __name__ == "__main__":
    asyncio.run(main())
