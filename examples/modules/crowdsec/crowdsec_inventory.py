# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather CrowdSec inventory facts over real SSH connections.

The script reads and validates ``inventory.json``, materializes ordinary
``Host`` objects, and gathers the six CrowdSec facts concurrently. Results are
printed in inventory order as JSON. Every connection is closed in ``finally``;
no operation or mutation is performed.

CrowdSec and ``cscli`` must already be installed and the inventory user must be
able to access the Local API database. Pass ``sudo=True`` to a fact's ``process``
method when the management identity requires elevation.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_inventory.py
"""

import asyncio
import json
from pathlib import Path

from reemote import (
    CrowdSecBouncers,
    CrowdSecCollections,
    CrowdSecDecisions,
    CrowdSecHubStatus,
    CrowdSecMachines,
    CrowdSecVersion,
    Host,
    gather_fact,
    validate_inventory,
)

FACTS = (
    CrowdSecVersion,
    CrowdSecDecisions,
    CrowdSecCollections,
    CrowdSecBouncers,
    CrowdSecMachines,
    CrowdSecHubStatus,
)


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        for fact in FACTS:
            values = await gather_fact(hosts, fact)
            print(f"== {fact.__name__} ==")
            for host in hosts:
                print(f"{host.name}: {json.dumps(values[host.name], indent=2)}")
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
