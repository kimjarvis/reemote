# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stage NAT and forwarding rules; changing the host's routing switch is opt-in.

``build_deploy`` creates the ``PRE``/``POST`` nat and ``FORWARD`` filter
chains, a ``checkpoint``, then DNAT, REDIRECT, MASQUERADE and SNAT rules plus
forward-return/forward-http accepts, all commented ``rma:``. Only ``--enable-
forwarding`` adds a ``sysctl.setting`` for ``net.ipv4.ip_forward`` with
``persist=False``, so the host-wide runtime routing switch is an explicit opt-
in; requests are ``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_nat.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, iptables, op, sysctl

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    FORWARD_CHAIN,
    POST_CHAIN,
    PRE_CHAIN,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def build_deploy(*, enable_forwarding=False):
    def deploy(host):
        for table, chain in (("nat", PRE_CHAIN), ("nat", POST_CHAIN), ("filter", FORWARD_CHAIN)):
            yield op(iptables.chain, name=f"Create {chain}", chain=chain, table=table,
                     wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield checkpoint(name="NAT lab chains exist")
        yield op(iptables.rule, name="Forward public HTTP to an internal server", table="nat",
                 chain=PRE_CHAIN, jump="DNAT", protocol="tcp", destination="203.0.113.10",
                 destination_port=80, to_destination="192.0.2.10:8080", comment="rma:dnat",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Redirect a local service port", table="nat",
                 chain=PRE_CHAIN, jump="REDIRECT", protocol="tcp", destination_port=18080,
                 to_ports=8080, comment="rma:redirect", wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Masquerade a dynamic uplink", table="nat",
                 chain=POST_CHAIN, jump="MASQUERADE", source="192.0.2.0/24",
                 out_interface="rma-wan0", comment="rma:masquerade",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Translate a fixed-address uplink", table="nat",
                 chain=POST_CHAIN, jump="SNAT", source="198.51.100.0/24",
                 out_interface="rma-wan1", to_source="203.0.113.20", comment="rma:snat",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Accept forwarded return traffic", chain=FORWARD_CHAIN,
                 jump="ACCEPT", ctstate=("ESTABLISHED", "RELATED"), comment="rma:fwd-return",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Permit the translated HTTP destination", chain=FORWARD_CHAIN,
                 jump="ACCEPT", protocol="tcp", destination="192.0.2.10", destination_port=8080,
                 ctstate=("NEW",), comment="rma:fwd-http", wait=5, sudo=True, when=is_ubuntu_or_redhat)
        if enable_forwarding:
            yield op(sysctl.setting, name="Enable IPv4 forwarding at runtime",
                     key="net.ipv4.ip_forward", value=1, persist=False,
                     sudo=True, when=is_ubuntu_or_redhat)
    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--enable-forwarding", action="store_true",
                     help="change the host-wide runtime routing switch; requires a gateway lab")
    args = cli.parse_args(argv)
    return await execute(load_inventory(args.inventory),
                         build_deploy(enable_forwarding=args.enable_forwarding),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
