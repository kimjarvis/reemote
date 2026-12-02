# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``caddy.CaddyVersion`` from hosts in ``inventory.json``.

Read and validate the inventory, materialize lazy SSH hosts, gather the fact
concurrently and print the version in inventory order. Missing executables report
None. All connections are closed in a finally block; pytest never runs this.

Run it with::

    uv run python examples/modules/caddy/caddy_version.py
"""

import asyncio
import json
from pathlib import Path

from reemote import CaddyVersion, Host, gather_fact, validate_inventory


async def main() -> None:
    hosts = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        versions = await gather_fact(hosts, CaddyVersion)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: {versions[host.name]} ==")


if __name__ == "__main__":
    asyncio.run(main())
