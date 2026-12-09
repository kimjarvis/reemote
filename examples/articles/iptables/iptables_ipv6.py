# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create the IPv6 companion without attaching it to the live input hook.

``iptables.chain`` builds ``IPV6_CHAIN`` at ``version=6``, a ``checkpoint``
precedes the rules, then v6 loopback and ESTABLISHED/RELATED accepts, a lab SSH
allow from ``2001:db8:1::/64``, and a loop of ``iptables.rule`` permits for the
required ICMPv6 types. Every request carries ``version=6`` and stays unattached
to the live hooks, all ``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_ipv6.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    IPV6_CHAIN,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

ICMPV6_TYPES = (
    "destination-unreachable", "packet-too-big", "time-exceeded", "parameter-problem",
    "echo-request", "echo-reply", "router-solicitation", "router-advertisement",
    "neighbour-solicitation", "neighbour-advertisement",
)


def deploy(host):
    yield op(iptables.chain, name="Create the isolated IPv6 chain", chain=IPV6_CHAIN,
             version=6, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="IPv6 chain exists")
    yield op(iptables.rule, name="Allow IPv6 loopback", chain=IPV6_CHAIN, jump="ACCEPT",
             version=6, in_interface="lo", comment="rma:v6-loopback",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Accept IPv6 return traffic", chain=IPV6_CHAIN, jump="ACCEPT",
             version=6, ctstate=("ESTABLISHED", "RELATED"), comment="rma:v6-established",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Allow lab IPv6 SSH", chain=IPV6_CHAIN, jump="ACCEPT",
             version=6, protocol="tcp", source="2001:db8:1::/64", destination_port=22,
             comment="rma:v6-ssh", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    for kind in ICMPV6_TYPES:
        yield op(iptables.rule, name=f"Allow ICMPv6 {kind}", chain=IPV6_CHAIN, jump="ACCEPT",
                 version=6, protocol="ipv6-icmp", icmpv6_type=kind, comment=f"rma:v6:{kind}",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
