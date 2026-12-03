# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Vim, kernel and distribution facts, plus the reboot-required marker."""

import asyncio
import sys
from pathlib import Path

from reemote import Host, Shell, apt, gather_action, gather_fact, server

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from linux_article_common import INVENTORY

__all__ = ["INVENTORY", "REBOOT_REQUIRED_COMMAND", "main"]


REBOOT_REQUIRED_COMMAND = (
    "if [ -f /var/run/reboot-required ]; then echo yes; else echo no; fi"
)


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        vim = await gather_fact(hosts, apt.DebPackage, "vim")
        kernels = await gather_fact(hosts, server.KernelVersion)
        distributions = await gather_fact(hosts, server.LinuxName)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for name in vim:
        package = vim[name]
        version = package["version"] if package else "not installed"
        print(
            f"{name}: {distributions[name]}, kernel {kernels[name]}, vim {version}"
        )

    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    results = await gather_action(hosts, Shell, command=REBOOT_REQUIRED_COMMAND)
    for name, result in results.items():
        print(f"{name}: reboot required: {result['stdout'].strip()}")


if __name__ == "__main__":
    asyncio.run(main())
