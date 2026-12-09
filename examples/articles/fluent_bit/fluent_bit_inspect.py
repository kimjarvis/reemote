# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read Fluent Bit facts and optionally the last 30 journal entries; never deploy.

A read-only ``inspect_hosts`` (``mutating=False``) gathers
``FluentBitVersion``, ``FluentBitConfigCheck``, ``FluentBitPlugins`` and
``FluentBitBufferStats`` plus the ``systemd`` service state and enabled flag,
and under ``--journal`` runs a ``journalctl`` action. It prints JSON and never
deploys; ``--check`` exits non-zero for an absent, invalid or inactive install,
and every host is closed in the ``finally``.

Run it with::

    uv run python examples/articles/fluent_bit/fluent_bit_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, Shell, gather_action, gather_fact
from reemote.modules.fluent_bit import (
    FluentBitBufferStats,
    FluentBitConfigCheck,
    FluentBitPlugins,
    FluentBitVersion,
)
from reemote.modules.systemd import SystemdServiceEnabled, SystemdServiceState

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fluent_bit_article_common import load_inventory, parser

JOURNAL_COMMAND = "journalctl -u fluent-bit --no-pager -n 30"


async def inspect_hosts(inventory, *, journal=False):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        versions = await gather_fact(hosts, FluentBitVersion)
        checks = await gather_fact(hosts, FluentBitConfigCheck)
        plugins = await gather_fact(hosts, FluentBitPlugins)
        buffers = await gather_fact(hosts, FluentBitBufferStats)
        states = await gather_fact(hosts, SystemdServiceState, "fluent-bit")
        enabled = await gather_fact(hosts, SystemdServiceEnabled, "fluent-bit")
        journals = (
            await gather_action(hosts, Shell, command=JOURNAL_COMMAND, sudo=True)
            if journal
            else {}
        )
        return {
            host.name: {
                "version": versions[host.name],
                "config": checks[host.name],
                "plugins": plugins[host.name],
                "storage": buffers[host.name],
                "state": states[host.name],
                "enabled": enabled[host.name],
                **({"journal": journals[host.name]} if journal else {}),
            }
            for host in hosts
        }
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument("--journal", action="store_true", help="read journal using sudo")
    cli.add_argument(
        "--check", action="store_true", help="fail for absent/invalid/inactive service"
    )
    args = cli.parse_args(argv)
    result = await inspect_hosts(load_inventory(args.inventory), journal=args.journal)
    print(json.dumps(result, indent=2))
    if args.check and any(
        not row["version"] or not row["config"]["valid"] or row["state"] != "active"
        for row in result.values()
    ):
        raise SystemExit(1)
    if args.journal and any(row["journal"]["exit_status"] for row in result.values()):
        raise SystemExit(1)
    return result


if __name__ == "__main__":
    asyncio.run(main())
