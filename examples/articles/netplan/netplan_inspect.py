# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read back what netplan actually holds, using the four netplan facts.

This script mutates nothing. It gathers the four facts the ``netplan`` module
offers:

* ``NetplanRenderer`` — ``networkd`` or ``NetworkManager``, the one scalar worth
  reading before touching a host, since a desktop box and a server box behave
  differently once a configuration is applied;
* ``NetplanFiles`` — the YAML files in ``/etc/netplan``, sorted, which is also the
  order netplan merges them;
* ``NetplanFile`` — the raw text of one file, so a managed drop-in can be checked
  for presence without parsing the merged document;
* ``NetplanConfig`` — the merged ``netplan get`` document, which is what the
  generator will act on regardless of which file contributed each key.

Each fact reads through the ``netplan get`` or ``cat`` form behind the firewall
family's two-tier elevation, because netplan files are ``0600`` root-owned: the
login user is refused, and the elevated re-read answers. Pass ``--check`` to exit
nonzero until every drop-in this article manages is present.

Run it with::

    uv run python examples/articles/netplan/netplan_inspect.py
    uv run python examples/articles/netplan/netplan_inspect.py --check
"""

import asyncio
import sys
import textwrap
from pathlib import Path

from reemote import (
    Host,
    NetplanConfig,
    NetplanFile,
    NetplanFiles,
    NetplanRenderer,
    gather_fact,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from netplan_article_common import MANAGED_DROPINS, load_inventory, parser


async def collect(hosts):
    """Gather all four fact groups across the hosts and align them per host."""
    renderers = await gather_fact(hosts, NetplanRenderer)
    listings = await gather_fact(hosts, NetplanFiles)
    merged = await gather_fact(hosts, NetplanConfig)
    managed = {}
    for path in MANAGED_DROPINS:
        texts = await gather_fact(hosts, NetplanFile, path)
        managed[path] = {name: text is not None for name, text in texts.items()}
    rows = {}
    for host in hosts:
        rows[host.name] = {
            "renderer": renderers[host.name] or "networkd (netplan's default)",
            "files": listings[host.name],
            "managed": {path: flags[host.name] for path, flags in managed.items()},
            "config": merged[host.name] or "(no readable netplan configuration)",
        }
    return rows


def managed_are_present(rows):
    """Whether every managed drop-in exists on every host."""
    return all(all(row["managed"].values()) for row in rows.values())


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero until every managed drop-in is present",
    )
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        rows = await collect(hosts)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for name, row in rows.items():
        print(f"== {name} ==")
        print(f"renderer: {row['renderer']}")
        print("files, in merge order:")
        for path in row["files"]:
            kind = "managed" if path in MANAGED_DROPINS else "unmanaged"
            print(f"  {path}  [{kind}]")
        print("managed drop-ins:")
        for path, present in row["managed"].items():
            print(f"  {path}: {'present' if present else 'absent'}")
        print("merged configuration:")
        print(textwrap.indent(row["config"], "  "))

    if args.check:
        if not managed_are_present(rows):
            incomplete = [
                name for name, row in rows.items() if not all(row["managed"].values())
            ]
            print(f"incomplete on: {', '.join(incomplete)}")
            raise SystemExit(1)
        print("every managed drop-in is present")
    return rows


if __name__ == "__main__":
    asyncio.run(main())
