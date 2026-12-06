# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Give every service its own rule, in the order the chain has to evaluate them.

The baseline chain accepts return traffic and nothing else decides a port, so this
example adds the service layer. Three ideas carry it.

**One custom chain, jumped to from ``input``.** ``services`` has no hook: it is an
ordinary chain, and ``input`` reaches it with ``ct state new jump services``. A
new connection is classified in one place instead of being repeated under every
port, and the jump itself is inserted at the top of ``input`` with
``position="insert"`` so it runs before the rules the baseline example appended.

**One rule per service, tagged with the service.** ``SERVICES`` is the whole
inventory of what may be reached, and each entry yields exactly one request whose
comment is ``reemote:allow-ssh``. Adding a port later is adding a tuple entry; the
run reconciles one rule and leaves the others alone. This is what replaces a
template that regenerates a firewall file and reloads it wholesale.

**A deny placed where it is seen first.** ``BLOCKS`` is inserted with
``position="insert"`` so it lands above the allows, and the last request removes
the telnet rule the fleet retired. ``present=False`` deletes the rule *this comment
owns*, whatever its current text is, and reports no change once it is gone.

Every address here is from the documentation ranges of RFC 5737, so the deny
matches no real client, and no request closes a port the operator is using. Run it
with::

    uv run python examples/articles/nftables/nftables_ports.py
    uv run python examples/articles/nftables/nftables_ports.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import nftables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    LAB_TABLE,
    execute,
    is_nftables_host,
    load_inventory,
    owned,
    parser,
)

SERVICES = (
    ("ssh", 22),
    ("http", 80),
    ("https", 443),
)
# Documentation-prefix source ranges, so the deny below can match no real client.
BLOCKS = (("192.0.2.0/24", "docnet"),)
RETIRED = ("telnet", 23)


def deploy(host):
    yield op(
        nftables.table,
        name="Create the lab table",
        table_name=LAB_TABLE,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.chain,
        name="Create the services chain",
        chain_name="services",
        table=LAB_TABLE,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Route new connections to the service chain",
        chain="input",
        table=LAB_TABLE,
        rule="ct state new jump services",
        comment=owned("services"),
        position="insert",
        sudo=True,
        when=is_nftables_host,
    )
    for name, port in SERVICES:
        yield op(
            nftables.rule,
            name=f"Allow {name}",
            chain="services",
            table=LAB_TABLE,
            rule=f"tcp dport {port} ct state new accept",
            comment=owned(f"allow-{name}"),
            sudo=True,
            when=is_nftables_host,
        )
    for prefix, tag in BLOCKS:
        yield op(
            nftables.rule,
            name=f"Block {tag} before the allows",
            chain="services",
            table=LAB_TABLE,
            rule=f"ip saddr {prefix} counter drop",
            comment=owned(f"block-{tag}"),
            position="insert",
            sudo=True,
            when=is_nftables_host,
        )
    name, port = RETIRED
    yield op(
        nftables.rule,
        name=f"Retire {name}",
        chain="services",
        table=LAB_TABLE,
        rule=f"tcp dport {port} ct state new accept",
        comment=owned(f"allow-{name}"),
        present=False,
        sudo=True,
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
