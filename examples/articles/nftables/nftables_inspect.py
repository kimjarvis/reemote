# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read back the live ruleset with the five nftables facts, and change nothing.

Every operation in this article starts by asking the same question -- what does the
kernel hold right now? -- and the ``nftables`` module answers it with five facts that
share a single ``nft -j list ruleset`` transport:

* ``NftablesTables`` -- tables keyed by ``(family, name)``, so an ``inet`` table and an
  ``ip`` table of the same name are two entries;
* ``NftablesChains`` -- chains keyed by ``(family, table, name)``, each with its
  ``type``, ``hook``, numeric ``priority`` and ``policy``;
* ``NftablesSets`` -- named sets *and* maps, with type, flags and sorted elements;
* ``NftablesRules`` -- rules in evaluation order, each with its ``handle``, its
  ``comment`` and its expression list;
* ``NftablesRuleset`` -- the same four groups in one object, for a single pass.

The point of four scoped facts rather than one big fact is that the operations consume
them separately: ``nftables.rule`` asks for the rules of one chain,
``nftables.set_elements`` for one set. This script asks for all of them, because an
operator auditing a host wants the whole picture in one connection.

Reading is the reason these facts have a two-tier read: an unprivileged ``nft`` prints
an empty ruleset rather than complaining, so each fact falls back to an elevated
``nft -j list ruleset``. Pass ``--check`` to exit nonzero until every table this
article manages is present with its hooked chain.

Run it with::

    uv run python examples/articles/nftables/nftables_inspect.py
    uv run python examples/articles/nftables/nftables_inspect.py --check
"""

import asyncio
import sys
from pathlib import Path

from reemote import (
    Host,
    NftablesChains,
    NftablesRules,
    NftablesSets,
    NftablesTables,
    gather_fact,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    ATOMIC_TABLE,
    LAB_TABLE,
    NAT_TABLE,
    load_inventory,
    parser,
    provision,
)

# The tables the article creates, with the base chain each one is expected to hook.
MANAGED = (
    ("inet", LAB_TABLE, "input"),
    ("inet", ATOMIC_TABLE, "input"),
    ("ip", NAT_TABLE, "postrouting"),
)
VERDICTS = (
    "accept",
    "drop",
    "return",
    "queue",
    "jump",
    "goto",
    "reject",
    "masquerade",
    "redirect",
    "snat",
    "dnat",
    "tproxy",
)


def verdict_of(rule):
    """The terminating statement of a rule, the way nft would print it."""
    for expression in rule.get("expr", []):
        for verb in VERDICTS:
            if verb not in expression:
                continue
            value = expression[verb]
            if verb in ("jump", "goto") and isinstance(value, dict):
                return f"{verb} {value.get('target', '?')}"
            return verb
    return "no verdict"


def counted_by(rule):
    """The counter a rule carries, or ``None`` when it has none."""
    for expression in rule.get("expr", []):
        counter = expression.get("counter")
        if isinstance(counter, dict):
            return counter.get("packets", 0), counter.get("bytes", 0)
    return None


async def collect(hosts):
    """Gather the four scoped facts and align them per host."""
    tables = await gather_fact(hosts, NftablesTables)
    chains = await gather_fact(hosts, NftablesChains)
    sets = await gather_fact(hosts, NftablesSets)
    rules = await gather_fact(hosts, NftablesRules)
    rows = {}
    for host in hosts:
        rows[host.name] = {
            "tables": tables[host.name],
            "chains": chains[host.name],
            "sets": sets[host.name],
            "rules": rules[host.name],
        }
    return rows


def managed_are_present(row):
    """Whether every managed table is loaded and hooked as the article expects."""
    return all(
        (family, table) in row["tables"] and (family, table, chain) in row["chains"]
        for family, table, chain in MANAGED
    )


def print_host(name, row):
    print(f"== {name} ==")
    managed_tables = {(family, table) for family, table, _ in MANAGED}
    foreign = [key for key in row["tables"] if key not in managed_tables]
    print(f"tables: {len(row['tables'])} total, {len(foreign)} not managed here")
    for family, table in sorted(row["tables"]):
        tag = "managed" if (family, table) in managed_tables else "other"
        print(f"  {family} {table}  [{tag}]")
    for family, table, chain in MANAGED:
        base = row["chains"].get((family, table, chain))
        if base is None:
            print(f"  {family} {table} {chain}: missing")
            continue
        hook = base.get("hook", "no hook")
        policy = base.get("policy", "accept")
        print(
            f"  {family} {table} {chain}: type {base.get('type', 'filter')} "
            f"hook {hook} priority {base.get('priority')} policy {policy}"
        )
    print("sets:")
    for (family, table, set_name), value in sorted(row["sets"].items()):
        if (family, table) not in managed_tables:
            continue
        flags = " ".join(value["flags"]) or "none"
        print(f"  {family} {table} {set_name}: {value['set_type']} flags {flags}")
        for element in value["elements"]:
            print(f"      {element}")
    print("rules this article owns:")
    for rule in row["rules"]:
        # Only the managed tables: a foreign rule whose comment happens to start
        # with the same prefix is somebody else's business.
        if (rule["family"], rule["table"]) not in managed_tables:
            continue
        comment = rule.get("comment")
        if not isinstance(comment, str) or not comment.startswith("reemote:"):
            continue
        counter = counted_by(rule)
        tally = f" counter packets {counter[0]} bytes {counter[1]}" if counter else ""
        print(
            f"  {rule['family']} {rule['table']} {rule['chain']} "
            f"handle {rule['handle']} [{comment}] {verdict_of(rule)}{tally}"
        )


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero until every managed table is loaded and hooked",
    )
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    await provision(inventory)
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        rows = await collect(hosts)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for name, row in rows.items():
        print_host(name, row)

    if args.check:
        incomplete = [name for name, row in rows.items() if not managed_are_present(row)]
        if incomplete:
            print(f"incomplete on: {', '.join(incomplete)}")
            raise SystemExit(1)
        print("every managed table is loaded and hooked")
    return rows


if __name__ == "__main__":
    asyncio.run(main())
