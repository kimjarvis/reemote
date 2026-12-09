# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read the Incus inventory facts from the lab hosts; never deploy.

The four facts run the ``incus`` CLI, which behaves identically on every
supported family, so the only per-host difference is how root is reached: the
reads are issued once per family group. Nothing here mutates a host, which is why
the script takes no ``--apply`` and provisions nothing.

Run it with::

    uv run python examples/articles/incus/incus_inspect.py
"""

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
from incus_article_common import load_inventory, parser, privilege_kwargs

LAB = {"pool": "fast", "network": "labbr0", "profile": "web", "instance": "web01"}


async def inspect_hosts(inventory):
    """Gather the four Incus fact groups per family and shape one row per host.

    A fact gather takes a single escalation spelling for its whole host list, so
    the fleet is grouped by ``host.family`` -- static inventory data -- and each
    group's four reads go out with its own tool: ``sudo`` on Ubuntu and RedHat,
    ``doas`` on the sudo-less Alpine host. Results are keyed by host name either
    way, so the rows below look the same whatever the inventory holds.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        groups = {}
        for host in hosts:
            groups.setdefault(host.family, []).append(host)
        instances, pools, networks, profiles = {}, {}, {}, {}
        for family, group in groups.items():
            become = privilege_kwargs(family)
            instances.update(await gather_fact(group, IncusInstances, **become))
            pools.update(await gather_fact(group, IncusStoragePools, **become))
            networks.update(await gather_fact(group, IncusNetworks, **become))
            profiles.update(await gather_fact(group, IncusProfiles, **become))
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
