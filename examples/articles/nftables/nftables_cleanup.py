# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Take the article's firewall back down, one table at a time.

Removing a table is the whole teardown: chains, sets and rules live inside it, so one
``delete table`` per managed table retires everything the examples added -- including
the rules whose handles moved when the kernel reloaded, which is exactly the bookkeeping
``nftables.rule`` would otherwise have to do here.

The three removals are the reason the examples never shared a table with anything else:
no request in this directory can delete a table a distribution frontend owns, and no
``flush ruleset`` appears anywhere in the article. The installed document is removed
with ``files.file(present=False)``, leaving the host as it was found.

Every request is idempotent in the removal direction: an absent table or file reports
"already absent" and yields no command, so this script converges on a clean host
exactly as the create scripts converge on a configured one. Run it with::

    uv run python examples/articles/nftables/nftables_cleanup.py
    uv run python examples/articles/nftables/nftables_cleanup.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, nftables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    ATOMIC_TABLE,
    LAB_TABLE,
    NAT_TABLE,
    RULESET_PATH,
    execute,
    is_nftables_host,
    load_inventory,
    parser,
)

# Family and table for each object the article created, most specific first.
MANAGED_TABLES = (
    ("inet", LAB_TABLE),
    ("inet", ATOMIC_TABLE),
    ("ip", NAT_TABLE),
)


def deploy(host):
    for family, name in MANAGED_TABLES:
        yield op(
            nftables.table,
            name=f"Remove {family} {name}",
            table_name=name,
            family=family,
            present=False,
            sudo=True,
            when=is_nftables_host,
        )
    yield op(
        files.file,
        name="Remove the ruleset document",
        path=RULESET_PATH,
        present=False,
        sudo=True,
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
