# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Extend the baseline with source-limited services and an explicit old-rule removal.

The deploy reuses ``iptables_baseline`` then a ``checkpoint``, and adds
``iptables.rule`` requests for SSH from the lab office, web 80/443, PostgreSQL
from each ``APP_SERVERS`` address plus a DROP for other clients, and metrics
from monitoring. It shows convergence in both directions by removing the
obsolete 8080 opening (``present=False``) and ending with a catch-all DROP, all
``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_services.py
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
from iptables_baseline import deploy as baseline

APP_SERVERS = ("192.0.2.10", "192.0.2.11", "192.0.2.12")


def deploy(host):
    yield from baseline(host)
    yield checkpoint(name="Baseline rules exist")
    yield op(iptables.rule, name="Allow SSH from the lab office", chain=INPUT_CHAIN,
             jump="ACCEPT", protocol="tcp", destination_port=22, source="192.0.2.0/24",
             comment="rma:ssh", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    for port in (80, 443):
        yield op(iptables.rule, name=f"Allow web TCP/{port}", chain=INPUT_CHAIN, jump="ACCEPT",
                 protocol="tcp", destination_port=port, comment=f"rma:web:{port}",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
    for address in APP_SERVERS:
        yield op(iptables.rule, name=f"Allow PostgreSQL from {address}", chain=INPUT_CHAIN,
                 jump="ACCEPT", protocol="tcp", source=address, destination_port=5432,
                 comment=f"rma:postgres:{address}", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Drop other PostgreSQL clients", chain=INPUT_CHAIN,
             jump="DROP", protocol="tcp", destination_port=5432,
             comment="rma:postgres:drop", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Allow metrics from monitoring", chain=INPUT_CHAIN,
             jump="ACCEPT", protocol="tcp", source="198.51.100.5", destination_port=9100,
             comment="rma:metrics", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Remove the obsolete application opening", chain=INPUT_CHAIN,
             jump="ACCEPT", protocol="tcp", destination_port=8080, comment="rma:old-app",
             present=False, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Drop unmatched lab input", chain=INPUT_CHAIN, jump="DROP",
             comment="rma:input-drop", wait=5, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
