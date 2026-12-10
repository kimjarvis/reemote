# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Build a stateful IPv4 baseline in an unattached user chain.

``iptables.chain`` creates the reserved ``INPUT_CHAIN`` (with ``wait=5``), a
``checkpoint`` gates the rules behind it, then four ``iptables.rule`` requests
accept loopback and ESTABLISHED/RELATED traffic, drop INVALID packets and allow
ICMP echo-request, each tagged with an ``rma:`` comment. The chain is
deliberately never attached to the live INPUT hook, so the baseline changes no
running traffic; all requests are ``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_baseline.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    INPUT_CHAIN,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(iptables.chain, name="Create the isolated input chain", chain=INPUT_CHAIN,
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="Input chain exists")
    yield op(iptables.rule, name="Allow loopback", chain=INPUT_CHAIN, jump="ACCEPT",
             in_interface="lo", comment="rma:loopback", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Accept return traffic", chain=INPUT_CHAIN, jump="ACCEPT",
             ctstate=("ESTABLISHED", "RELATED"), comment="rma:established",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Drop invalid packets", chain=INPUT_CHAIN, jump="DROP",
             ctstate=("INVALID",), comment="rma:invalid", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Allow IPv4 ping", chain=INPUT_CHAIN, jump="ACCEPT",
             protocol="icmp", icmp_type="echo-request", comment="rma:ping",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
