# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Match a named set instead of one rule per address, and own its membership.

A deny list grows far faster than a rule list should. nftables keeps the two apart:
a *set* holds the addresses, one *rule* references it by name, and the set can hold
ranges rather than one entry per host. This example writes both halves.

``nftables.set`` owns the definition -- ``type ipv4_addr`` with the ``interval``
flag, so a /24 is one element rather than 254 -- and it is the only nftables
operation that can *replace* an object rather than add or remove it: changing a type
or a flag is one atomic delete-and-add transaction, so no window opens in which the
set the live rule references is missing.

``nftables.set_elements`` owns the membership. ``elements`` is the wanted content and
``exclusive=True`` says nothing else may stay, so one request emits one transaction
that adds the missing prefixes and deletes the extra ones. Without ``exclusive`` the
operation only ever adds, which is the right default for a list another tool also
feeds -- an intrusion-prevention service, for instance -- and the wrong default for a
list this deploy owns outright.

The rule then holds the set by name: ``ip saddr @docnets counter drop``. Matching
``@docnets`` is a single lookup whatever the set holds, so rotating the list is a
membership change rather than a ruleset reload. Both prefixes are RFC 5737
documentation space, so the drop can never match a real client of the demo host.

Run it with::

    uv run python examples/articles/nftables/nftables_sets.py
    uv run python examples/articles/nftables/nftables_sets.py --apply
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

SET_NAME = "docnets"
SET_TYPE = "ipv4_addr"
SET_FLAGS = ("interval",)
# The membership this deploy owns: two documentation prefixes. ``exclusive=True``
# also drops any third prefix an operator added to the set by hand.
WANTED = ("192.0.2.0/24", "198.51.100.0/24")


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
    yield op(
        nftables.set,
        name="Ensure the docnets set",
        set_name=SET_NAME,
        table=LAB_TABLE,
        set_type=SET_TYPE,
        flags=SET_FLAGS,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.set_elements,
        name="Publish the documentation prefixes",
        set_name=SET_NAME,
        table=LAB_TABLE,
        elements=WANTED,
        exclusive=True,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Drop traffic the set names",
        chain="input",
        table=LAB_TABLE,
        rule=f"ip saddr @{SET_NAME} counter drop",
        comment=owned(SET_NAME),
        sudo=True,
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
