# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write the stateful input baseline an nftables firewall needs before anything else.

Three operations carry the whole recipe. ``nftables.table`` owns the container:
one ``inet`` table named ``reemote_lab`` that every later example in this article
adds to, so no request ever has to touch a table somebody else owns.
``nftables.chain`` owns the hook binding -- ``type filter hook input priority
filter`` -- and, unlike a bare ``nft add chain``, reports a difference when the
*binding* differs: a chain that exists at another priority is replaced in one
atomic transaction rather than left in place because the name was already taken.
``nftables.rule`` then writes the four statements themselves.

Each rule carries an ownership comment (``reemote:loopback`` and friends). That
comment is what the operation matches on, which is why editing one statement
replaces it in place instead of appending a fifth rule and leaving the old one
behind. The rule texts are deliberately the four every upstream baseline uses:
accept what the loopback interface carries, accept packets a tracked connection
has already accepted, drop what conntrack cannot explain, and let ICMP through.
The order is the order below, because the first terminating verdict wins.

Nothing here can lock the operator out: the chain policy stays ``accept``, the
only drop is for ``invalid`` packets, and the host's own ``INPUT`` path is
untouched apart from these rules. Run it with::

    uv run python examples/articles/nftables/nftables_baseline.py
    uv run python examples/articles/nftables/nftables_baseline.py --apply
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

# The baseline statements, in evaluation order: loopback, tracked traffic,
# untrackable traffic, then ICMP. ``ct state established,related`` is the short
# spelling of a two-value membership test; nft reads it back the same way.
BASELINE_RULES = (
    ('iifname "lo" accept', "loopback"),
    ("ct state established,related accept", "returning"),
    ("ct state invalid counter drop", "invalid"),
    ("ip protocol icmp accept", "icmp"),
)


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
        name="Bind the input chain",
        chain_name="input",
        table=LAB_TABLE,
        chain_type="filter",
        hook="input",
        priority="filter",
        policy="accept",
        sudo=True,
        when=is_nftables_host,
    )
    for text, tag in BASELINE_RULES:
        yield op(
            nftables.rule,
            name=f"Baseline {tag}",
            chain="input",
            table=LAB_TABLE,
            rule=text,
            comment=owned(tag),
            sudo=True,
            when=is_nftables_host,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
