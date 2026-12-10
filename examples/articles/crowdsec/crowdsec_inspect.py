# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read peer health and detection/enforcement registrations without printing secrets.

A read-only gather with ``mutating=False``: it collects
``wireguard.WireguardPeers`` handshakes and ``crowdsec.CrowdSecCollections``
for every fleet host, plus ``CrowdSecMachines``, ``CrowdSecBouncers`` and
``CrowdSecDecisions`` on the hub, and prints a JSON summary. No configuration
is applied and no credential material is emitted, and each host is closed in
the ``finally``.

Run it with::

    uv run python examples/articles/crowdsec/crowdsec_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, crowdsec, gather_fact, wireguard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import INTERFACE, load_inventory, parser


async def inspect_fleet(inventory):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        peers = await gather_fact(hosts, wireguard.WireguardPeers, INTERFACE, sudo=True)
        collections = await gather_fact(hosts, crowdsec.CrowdSecCollections, sudo=True)
        hubs = [host for host in hosts if host.extra["crowdsec_role"] == "hub"]
        machines = await gather_fact(hubs, crowdsec.CrowdSecMachines, sudo=True)
        bouncers = await gather_fact(hubs, crowdsec.CrowdSecBouncers, sudo=True)
        decisions = await gather_fact(hubs, crowdsec.CrowdSecDecisions, sudo=True)
        summary = {
            host.name: {
                "peer_handshakes": [
                    row["latest_handshake"] for row in peers[host.name].values()
                ],
                "collections": sorted(collections[host.name]),
            }
            for host in hosts
        }
        for host in hubs:
            summary[host.name].update(
                machines=sorted(machines[host.name]),
                bouncers=sorted(bouncers[host.name]),
                decisions=len(decisions[host.name]),
            )
        print(json.dumps(summary, indent=2))
        return summary
    finally:
        for host in hosts:
            await host.aclose()


async def main(argv=None):
    args = parser(__doc__, mutating=False).parse_args(argv)
    await inspect_fleet(load_inventory(args.inventory))


if __name__ == "__main__":
    asyncio.run(main())
