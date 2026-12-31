# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read back the tailnet and WireGuard state a fleet is actually in.

This script mutates nothing. It gathers the facts the two modules offer and prints
one JSON object per host, so an operator can see the same values the write
operations compared against:

* ``TailscaleStatus`` — backend state, online flag, tailnet name and this node's
  MagicDNS name;
* ``TailscaleIPs`` — the IPv4 and IPv6 addresses the tailnet assigned;
* ``TailscalePrefs`` — advertised routes and the accept/exit/SSH flags, which is
  what ``configure_node`` reconciles against;
* ``TailscalePeerCount`` — how many peers the daemon currently knows;
* ``WireguardInterfaces`` — the raw ``wg`` interfaces up on the host.

Every fact reads through the same two-tier probe the operations use, so an
elevated ``tailscale status --json`` answers even when the login user cannot run
it. Each host is first checked for the client itself: a missing binary would fail
the whole read rather than answer empty, so a host without one is skipped and
named. Pass ``--check`` to exit nonzero until each *inspected* host reports the
tailnet ``Running`` — the readiness gate between a node being installed and usable.

Run it with::

    uv run python examples/articles/tailscale/tailscale_inspect.py
    uv run python examples/articles/tailscale/tailscale_inspect.py --check
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    Host,
    TailscaleIPs,
    TailscalePeerCount,
    TailscalePrefs,
    TailscaleStatus,
    Which,
    WireguardInterfaces,
    gather_fact,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tailscale_article_common import load_inventory, parser


async def collect(hosts):
    """Gather the tailscale and wireguard facts and align them per host."""
    statuses = await gather_fact(hosts, TailscaleStatus, sudo=True)
    ips = await gather_fact(hosts, TailscaleIPs, sudo=True)
    prefs = await gather_fact(hosts, TailscalePrefs, sudo=True)
    peers = await gather_fact(hosts, TailscalePeerCount, sudo=True)
    interfaces = await gather_fact(hosts, WireguardInterfaces, sudo=True)
    rows = {}
    for host in hosts:
        status = statuses[host.name]
        rows[host.name] = {
            "backend_state": status["backend_state"],
            "online": status["online"],
            "tailnet": status["current_tailnet"],
            "dns_name": status["self_dns_name"],
            "tailscale_ips": ips[host.name],
            "advertise_routes": prefs[host.name]["advertise_routes"],
            "accept_routes": prefs[host.name]["accept_routes"],
            "ssh_enabled": prefs[host.name]["ssh_enabled"],
            "peer_count": peers[host.name],
            "wireguard_interfaces": interfaces[host.name],
        }
    return rows


def tailnets_are_up(rows):
    """Whether every host reports the Tailscale backend as Running."""
    return all(row["backend_state"] == "Running" for row in rows.values())


async def with_client(inventory):
    """Keep the entries whose host carries the ``tailscale`` command.

    Every fact below shells out to the client, so on a host that has none the
    read-only gather fails outright -- *command not found* on
    ``tailscale status --json`` -- instead of reporting a node that has no tailnet.
    ``Which`` is the same presence read the provisioners use, so a host without the
    client is named in the output rather than silently dropped: run this script's
    sibling ``tailscale_install.py`` with ``--apply``, or the article's sibling
    ``provision_tailscale.py``, to put the binary back.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        found = await gather_fact(hosts, Which, "tailscale")
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    present = [entry for entry in inventory if found.get(entry["host"])]
    missing = sorted(
        entry["host"] for entry in inventory if not found.get(entry["host"])
    )
    if missing:
        print("== Skipped (no tailscale client): " + ", ".join(missing) + " ==")
    return present


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero until every host reports the tailnet as Running",
    )
    args = cli.parse_args(argv)
    inventory = await with_client(load_inventory(args.inventory))
    rows = {}
    if inventory:
        hosts = [Host.from_inventory(entry) for entry in inventory]
        try:
            rows = await collect(hosts)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
    else:
        print("No selected host carries the tailscale client; nothing to read.")

    for name, row in rows.items():
        print(f"== {name} ==")
        print(json.dumps(row, indent=2))

    if args.check:
        if not rows:
            print("no host carries the tailscale client; nothing was inspected")
            raise SystemExit(1)
        if not tailnets_are_up(rows):
            down = [name for name, row in rows.items() if row["backend_state"] != "Running"]
            print(f"tailnet not up on: {', '.join(down)}")
            raise SystemExit(1)
        print("every host reports the tailnet as Running")
    return rows


if __name__ == "__main__":
    asyncio.run(main())
