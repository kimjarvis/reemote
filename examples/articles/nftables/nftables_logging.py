# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Log what a chain decided, and keep the log lines attributable.

A drop that is invisible is a drop somebody else will spend an afternoon finding.
nftables makes logging an ordinary statement rather than a side effect, and this
example puts it in a chain of its own: ``log_drop`` holds a rate-limited log
followed by a plain drop, and ``input`` reaches it with
``iifname "lab0" jump log_drop``.

Four details make the pattern worth the extra chain.

**The prefix is the record.** ``log prefix "reemote-lab: "`` puts the name of the
owning deploy in every kernel line, so a journal full of nftables drops can be
sorted by whoever wrote them. Note that the statement carries both a log and a
counter: ``counter`` is a separate expression in nft's own read-back, which is why
``nftables.rule`` compares the whole expression list rather than a substring.

**The limit is a rule, not a log option.** ``limit rate 5/minute burst 10 packets``
costs a token bucket rather than a kernel flag, and it sits *before* the log in a
rule that has no verdict. Packets past the budget fall through to the drop below
and are still dropped -- only the log line stops. nft fills the burst in when it
reads the rule back, and the module canonicalizes both spellings, so the rule
converges on the second pass whatever the kernel echoed.

**A custom chain is evaluated only when reached.** ``log_drop`` has no hook, so it
costs nothing on the packets that never jump to it, and the jump rule is one object
the deploy owns -- retarget it at a different chain without touching the statements.

**The match is unreachable by design.** ``lab0`` is an interface this lab does not
have, so the drop below can log and drop nothing on a live host. The counters prove
the plumbing: an accepted rule reports ``packets 0 bytes 0`` and stays converged run
after run, which is the point -- an idempotence check must not need traffic.

Run it with::

    uv run python examples/articles/nftables/nftables_logging.py
    uv run python examples/articles/nftables/nftables_logging.py --apply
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

LOG_CHAIN = "log_drop"
LOG_PREFIX = "reemote-lab: "
# The token bucket in front of the log statement. The burst is spelled out because
# nft's own default is five packets whatever the rate says.
LOG_LIMIT = "limit rate 5/minute burst 10 packets"
# A device this lab does not have, so the log-and-drop below can never fire.
LOG_INTERFACE = "lab0"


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
        nftables.chain,
        name="Create the log chain",
        chain_name=LOG_CHAIN,
        table=LAB_TABLE,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Rate-limit the log line",
        chain=LOG_CHAIN,
        table=LAB_TABLE,
        rule=f'{LOG_LIMIT} log prefix "{LOG_PREFIX}" counter',
        comment=owned("log-limit"),
        position="insert",
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Drop what the log chain saw",
        chain=LOG_CHAIN,
        table=LAB_TABLE,
        rule="counter drop",
        comment=owned("log-drop"),
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Reach the log chain from input",
        chain="input",
        table=LAB_TABLE,
        rule=f'iifname "{LOG_INTERFACE}" jump {LOG_CHAIN}',
        comment=owned("log-jump"),
        sudo=True,
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
