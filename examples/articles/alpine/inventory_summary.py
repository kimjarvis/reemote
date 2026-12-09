# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather a read-only host summary from the real Alpine inventory host.

This script deploys nothing. It builds a ``Host`` per inventory entry and reads
three facts with ``gather_fact`` -- ``server.Hostname``,
``server.LinuxDistribution`` and ``hardware.Memory`` -- printing a one-line
summary per host. The ``finally`` block closes every host so no connection
leaks, and the error guard turns an unreachable host into a clean exit rather
than a traceback.

Run it with::

    uv run python examples/articles/alpine/inventory_summary.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    hardware,
    server,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from alpine_article_common import INVENTORY

__all__ = ["INVENTORY", "main"]


async def main() -> None:
    hosts: list[Host] = []
    try:
        hosts = [Host.from_inventory(entry) for entry in INVENTORY]
        names = await gather_fact(hosts, server.Hostname)
        distributions = await gather_fact(hosts, server.LinuxDistribution)
        memory = await gather_fact(hosts, hardware.Memory)
        for host in hosts:
            print(
                f"{host.name}: hostname={names[host.name]} "
                f"distribution={distributions[host.name]} memory={memory[host.name]}"
            )
    except (InventoryError, CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
