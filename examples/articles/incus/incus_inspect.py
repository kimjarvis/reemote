# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read the Incus inventory facts from the lab hosts; never deploy."""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, gather_fact
from reemote.modules.incus import (
    IncusInstances,
    IncusNetworks,
    IncusProfiles,
    IncusStoragePools,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import load_inventory, parser

LAB = {"pool": "fast", "network": "labbr0", "profile": "web", "instance": "web01"}


async def inspect_hosts(inventory):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        instances = await gather_fact(hosts, IncusInstances, sudo=True)
        pools = await gather_fact(hosts, IncusStoragePools, sudo=True)
        networks = await gather_fact(hosts, IncusNetworks, sudo=True)
        profiles = await gather_fact(hosts, IncusProfiles, sudo=True)
        return {
            host.name: {
                "instances": {
                    name: (record.get("status") or "").lower()
                    for name, record in sorted(instances[host.name].items())
                },
                "pools": sorted(pools[host.name]),
                "networks": sorted(networks[host.name]),
                "profiles": sorted(profiles[host.name]),
            }
            for host in hosts
        }
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def lab_is_complete(rows):
    return all(
        LAB["pool"] in row["pools"]
        and LAB["network"] in row["networks"]
        and LAB["profile"] in row["profiles"]
        and row["instances"].get(LAB["instance"]) == "running"
        for row in rows.values()
    )


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument(
        "--check", action="store_true", help="fail when the lab resources are absent"
    )
    args = cli.parse_args(argv)
    result = await inspect_hosts(load_inventory(args.inventory))
    print(json.dumps(result, indent=2))
    if args.check and not lab_is_complete(result):
        raise SystemExit(1)
    return result


if __name__ == "__main__":
    asyncio.run(main())
