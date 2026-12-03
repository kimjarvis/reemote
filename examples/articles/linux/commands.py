# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run immediate commands concurrently across the real Ubuntu inventory hosts."""

import asyncio
import sys
from pathlib import Path

from reemote import Host, Shell, gather_action

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from linux_article_common import INVENTORY

__all__ = ["COMMANDS", "INVENTORY", "main"]

COMMANDS = ("uname -r", "uptime", "journalctl --no-pager -n 1")


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    for command in COMMANDS:
        results = await gather_action(hosts, Shell, command=command)
        print(f"$ {command}")
        for name, result in results.items():
            print(f"{name}: {result['stdout'].strip()}")


if __name__ == "__main__":
    asyncio.run(main())
