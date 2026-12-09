# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Demonstrate the article's primary/fallback probes without executing tasks.

No deploy is sent here. For each inventory host the script runs a ``test -x``
probe through ``gather_action(hosts, Shell, ...)`` and, only when the primary
task is missing, a second probe for the fallback, printing the outcome per
host. It illustrates how immediate ``Shell`` actions replace Ansible
``assert``/``stat`` conditionals while the
``CommandError``/``HostConnectionError`` guard keeps a lost host from crashing
the run.

Run it with::

    uv run python examples/articles/alpine/fallback.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    Shell,
    gather_action,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from alpine_article_common import INVENTORY

__all__ = ["INVENTORY", "main"]


async def main() -> None:
    try:
        hosts = [Host.from_inventory(entry) for entry in INVENTORY]
        by_name = {host.name: host for host in hosts}
        primary = await gather_action(
            hosts,
            Shell,
            command="test -x /opt/app/primary-task.sh",
        )
        for name, result in primary.items():
            if result["exit_status"] != 0:
                fallback = await gather_action(
                    [by_name[name]],
                    Shell,
                    command="test -x /opt/app/fallback-task.sh",
                )
                print(name, "fallback", fallback[name])
            else:
                print(name, "primary available")
    except (InventoryError, CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
