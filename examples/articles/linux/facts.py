# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Vim, kernel and distribution facts, plus the reboot-required marker.

The read-only gather groups hosts by family and pulls the vim version from each
family's ``PACKAGE_FACTS`` entry, then ``server.KernelVersion`` and
``server.LinuxName``, printing a per-host line. A separate ``gather_action``
runs a ``test -f /var/run/reboot-required`` shell probe, and every host is
closed in the ``finally``.

Run it with::

    uv run python examples/articles/linux/facts.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import Host, Shell, gather_action, gather_fact, server

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from linux_article_common import INVENTORY, PACKAGE_FACTS, static_family

__all__ = ["INVENTORY", "REBOOT_REQUIRED_COMMAND", "main"]


REBOOT_REQUIRED_COMMAND = (
    "if [ -f /var/run/reboot-required ]; then echo yes; else echo no; fi"
)


async def gather_vim_versions(hosts: list[Host]) -> dict:
    """Gather the package fact once per family group; a gather takes one spelling."""
    groups: dict[str, list[Host]] = {}
    for host in hosts:
        groups.setdefault(static_family(host), []).append(host)
    versions: dict = {}
    for family, group in groups.items():
        versions.update(await gather_fact(group, PACKAGE_FACTS[family], "vim"))
    return versions


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        vim = await gather_vim_versions(hosts)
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
