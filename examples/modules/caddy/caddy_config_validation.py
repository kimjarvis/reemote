# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``caddy.CaddyConfigValidation`` from hosts in ``inventory.json``.

The fact runs ``caddy validate`` against the default Caddyfile and returns its
verdict plus warning and error lines. Results are printed as JSON in inventory
order; all SSH connections are closed even when gathering fails.

Run it with::

    uv run python examples/modules/caddy/caddy_config_validation.py
"""

import asyncio
import json
from pathlib import Path

from reemote import CaddyConfigValidation, Host, gather_fact, validate_inventory


async def main() -> None:
    hosts = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, CaddyConfigValidation)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name} ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
