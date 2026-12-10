# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Freeze a fact before a conditional deploy and demonstrate change barriers.

``main`` first gathers ``server.LinuxName`` for every host, closes over the
resulting frozenset of Ubuntu/Debian names, and ``build_debian_deploy`` yields
``apt.packages`` build-essential only for those eligible hosts -- a fact frozen
before the deploy, never a live per-phase read. ``changed_from_report`` shows
how to freeze a change outcome between two runs for a downstream barrier.

Run it with::

    uv run python examples/articles/linux/conditional.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, apt, gather_fact, op, server

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from linux_article_common import INVENTORY, execute, parse_apply_flag

__all__ = [
    "INVENTORY",
    "build_debian_deploy",
    "changed_from_report",
    "main",
]


def build_debian_deploy(names: frozenset[str]):
    """Close over a frozen fact snapshot, never a per-phase live read."""
    eligible = frozenset(names)

    def deploy(host: Host) -> Generator[OperationRequest]:
        if host.name not in eligible:
            return
        yield op(
            apt.packages,
            name="Install Debian build tools",
            packages=("build-essential",),
            sudo=True,
        )

    return deploy


def changed_from_report(report, notifying: frozenset[str]) -> frozenset[str]:
    """Freeze the change outcome between two complete runs."""
    return frozenset(
        entry.host
        for entry in report.log
        if entry.changed and entry.name in notifying
    )


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        distributions = await gather_fact(hosts, server.LinuxName)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    names = frozenset(
        name
        for name, distribution in distributions.items()
        if distribution and distribution.lower() in ("ubuntu", "debian")
    )
    apply_changes = parse_apply_flag(__doc__)
    await execute(build_debian_deploy(names), apply_changes=apply_changes)


if __name__ == "__main__":
    asyncio.run(main())
