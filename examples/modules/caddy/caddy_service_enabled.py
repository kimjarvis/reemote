# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``caddy.CaddyServiceEnabled`` from hosts in ``inventory.json``.

Read the boot-enabled state of ``caddy.service`` through the shared systemd fact,
print results in inventory order and close every connection in a finally block.

Run it with::

    uv run python examples/modules/caddy/caddy_service_enabled.py
"""

import asyncio
import json
from pathlib import Path

from reemote import CaddyServiceEnabled, Host, gather_fact, validate_inventory


async def main() -> None:
    hosts = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, CaddyServiceEnabled)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(json.dumps({host.name: results[host.name]}))


if __name__ == "__main__":
    asyncio.run(main())
