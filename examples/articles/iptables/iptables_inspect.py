# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Inspect both IP families, NAT, counters, loaded extensions and snapshot drift.

Built ``mutating=False``, ``collect`` gathers the IPv4 and IPv6
version/chains/rules facts, the ordered rules, the ``nat``-table rules,
``IptablesModules`` and both persistence snapshots, then prints the mapping as
JSON. ``--check-saved`` exits non-zero when either snapshot is missing or has
drifted from the live ruleset, and the script never deploys.

Run it with::

    uv run python examples/articles/iptables/iptables_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, gather_fact, iptables

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import SNAPSHOT4, SNAPSHOT6, load_inventory, parser


async def collect(inventory):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        return {
            "version4": await gather_fact(hosts, iptables.IptablesVersion),
            "version6": await gather_fact(hosts, iptables.Ip6tablesVersion),
            "chains4": await gather_fact(hosts, iptables.IptablesChains),
            "rules4": await gather_fact(hosts, iptables.IptablesRules),
            "ordered4": await gather_fact(hosts, iptables.IptablesRulesOrdered),
            "nat": await gather_fact(hosts, iptables.IptablesRules, table="nat"),
            "chains6": await gather_fact(hosts, iptables.Ip6tablesChains),
            "rules6": await gather_fact(hosts, iptables.Ip6tablesRules),
            "modules": await gather_fact(hosts, iptables.IptablesModules),
            "saved4": await gather_fact(hosts, iptables.IptablesPersistence, path=SNAPSHOT4),
            "saved6": await gather_fact(hosts, iptables.Ip6tablesPersistence, path=SNAPSHOT6),
        }
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument("--check-saved", action="store_true", help="fail if either snapshot differs or is missing")
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print("No Ubuntu or RedHat hosts in the inventory; nothing to do.")
        return None
    data = await collect(inventory)
    print(json.dumps(data, indent=2, sort_keys=True))
    if args.check_saved and not all(
        synced for scope in ("saved4", "saved6") for synced in data[scope].values()
    ):
        raise SystemExit("Snapshots are missing or drifted; review the live rules before saving.")
    return data


if __name__ == "__main__":
    asyncio.run(main())
