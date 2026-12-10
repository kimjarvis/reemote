# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Demonstrate ordered SSH rate limiting and bounded logging in an isolated chain.

After creating ``RATE_CHAIN`` and a ``checkpoint``, ordered ``iptables.rule``
requests accept established sessions, limit new SSH to ``3/min`` (burst 3), LOG
excess at ``6/min`` with a bounded prefix, DROP the remainder, and insert a
trusted-source exception at ``position=1``. The isolation and comments keep the
demonstration off the live hooks; all requests are
``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_rate_limit.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    RATE_CHAIN,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(iptables.chain, name="Create the isolated rate-limit chain", chain=RATE_CHAIN,
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="Rate-limit chain exists")
    yield op(iptables.rule, name="Preserve established sessions", chain=RATE_CHAIN,
             jump="ACCEPT", ctstate=("ESTABLISHED", "RELATED"), comment="rma:rate-established",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Limit new SSH packets", chain=RATE_CHAIN, jump="ACCEPT",
             protocol="tcp", destination_port=22, ctstate=("NEW",), limit="3/min",
             limit_burst=3, comment="rma:ssh-limit", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Log excess SSH packets", chain=RATE_CHAIN, jump="LOG",
             protocol="tcp", destination_port=22, ctstate=("NEW",), limit="6/min",
             limit_burst=10, log_prefix="RMA SSH: ", log_level=6, comment="rma:ssh-log",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Drop excess SSH packets", chain=RATE_CHAIN, jump="DROP",
             protocol="tcp", destination_port=22, ctstate=("NEW",), comment="rma:ssh-excess",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Insert a trusted-source exception", chain=RATE_CHAIN,
             jump="ACCEPT", protocol="tcp", destination_port=22, source="192.0.2.50",
             position=1, comment="rma:ssh-exception", wait=5, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
