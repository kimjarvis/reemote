# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read package versions, repository configuration, groups and pending updates.

A read-only gather built with ``mutating=False``: for every selected RedHat
host it collects ``server.LinuxDistribution``, ``dnf.DnfPackages``,
``DnfRepositories``, ``DnfRepoList``, ``DnfGroups``, ``DnfAvailableGroups`` and
``DnfUpgradable`` facts and prints the combined mapping as JSON. No operation
is deployed, and each host is closed in the ``finally``.

Run it with::

    uv run python examples/articles/dnf/dnf_article_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, dnf, gather_fact, server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import load_inventory, parser


async def collect(inventory):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        distributions = await gather_fact(hosts, server.LinuxDistribution)
        packages = await gather_fact(hosts, dnf.DnfPackages)
        repositories = await gather_fact(hosts, dnf.DnfRepositories)
        runtime_repos = await gather_fact(hosts, dnf.DnfRepoList)
        installed = await gather_fact(hosts, dnf.DnfGroups)
        available = await gather_fact(hosts, dnf.DnfAvailableGroups)
        updates = await gather_fact(hosts, dnf.DnfUpgradable)
        return {
            host.name: {
                "distribution": distributions[host.name],
                "packages": packages[host.name],
                "repositories": repositories[host.name],
                "runtime_repositories": runtime_repos[host.name],
                "installed_groups": installed[host.name],
                "available_groups": available[host.name],
                "updates": updates[host.name],
            }
            for host in hosts
        }
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def main(argv=None):
    args = parser(__doc__, mutating=False).parse_args(argv)
    result = await collect(load_inventory(args.inventory))
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    asyncio.run(main())
