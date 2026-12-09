# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read daemon, default zone, both rule scopes and optional service definitions.

Built ``mutating=False``, ``collect`` provisions the daemon then gathers
``FirewalldStatus``, ``FirewalldDefaultZone`` and ``FirewalldZones`` for both
runtime and permanent scopes (and ``FirewalldServices`` under ``--services``),
printing the mapping as JSON. ``--check`` asserts the full configured baseline
-- zones, sources, services, ports, the rich rule, forward port and ICMP block
-- so an incomplete lab surfaces as a raised error rather than silent drift.

Run it with::

    uv run python examples/articles/firewalld/firewalld_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, firewalld, gather_fact

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    APP_PORTS,
    RICH_RULE,
    SERVICE,
    SOURCES,
    ZONES,
    load_inventory,
    parser,
)
from firewalld_install import provision


async def collect(inventory, *, services=False):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        result = {
            "status": await gather_fact(hosts, firewalld.FirewalldStatus),
            "default_zone": await gather_fact(hosts, firewalld.FirewalldDefaultZone),
            "runtime": await gather_fact(hosts, firewalld.FirewalldZones),
            "permanent": await gather_fact(hosts, firewalld.FirewalldZones, permanent=True),
        }
        if services:
            result["services"] = await gather_fact(hosts, firewalld.FirewalldServices)
        return result
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def check(data):
    for name, status in data["status"].items():
        if not status["running"]:
            raise RuntimeError(f"{name}: firewalld is not running")
        for scope in ("runtime", "permanent"):
            for zone, source in zip(ZONES, SOURCES):
                record = data[scope][name].get(zone)
                if (record is None or source not in record["sources"]
                        or not {"http", "https", SERVICE} <= set(record["services"])
                        or not {"9100/tcp", "5000-5010/udp"} <= set(record["ports"])
                        or "ftp" in record["services"] or "9000/tcp" in record["ports"]):
                    raise RuntimeError(f"{name}: incomplete baseline in {scope}/{zone}")
            dev, test = (data[scope][name][zone] for zone in ZONES)
            if (RICH_RULE not in dev["rich_rules"]
                    or "port=18081:proto=tcp:toport=8080:toaddr=" not in dev["forward_ports"]
                    or "echo-request" not in test["icmp_blocks"]):
                raise RuntimeError(f"{name}: incomplete advanced rules in {scope}")
        if "services" in data:
            definition = data["services"][name].get(SERVICE)
            if definition is None or not set(APP_PORTS) <= set(definition["ports"]):
                raise RuntimeError(f"{name}: incomplete application definition")


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument("--services", action="store_true", help="also read all service definitions")
    cli.add_argument("--check", action="store_true", help="require the configured lab baseline")
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    await provision(inventory)
    data = await collect(inventory, services=args.services)
    print(json.dumps(data, indent=2, sort_keys=True))
    if args.check:
        check(data)
    return data


if __name__ == "__main__":
    asyncio.run(main())
