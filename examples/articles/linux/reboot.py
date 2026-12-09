# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reboot real Ubuntu hosts, then wait for a new boot ID and report uptime.

This is deliberately destructive. It requires both ``--apply`` and
``--confirm-reboot``; the default is a read-only preview of the current boot IDs.

Run it with::

    uv run python examples/articles/linux/reboot.py
"""

import argparse
import asyncio
import sys
from pathlib import Path

from reemote import Host, HostConnectionError, Shell, WaitForConnection, gather_action

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from linux_article_common import INVENTORY, privilege_kwargs, static_family

__all__ = ["INVENTORY", "main", "parse_args", "wait_for_new_boot"]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="reboot the hosts")
    parser.add_argument(
        "--confirm-reboot",
        action="store_true",
        help="confirm that interrupting these hosts is acceptable",
    )
    return parser.parse_args(argv)


async def wait_for_new_boot(hosts, old_boot_ids):
    """Poll until every host has a new boot ID, then print its uptime."""
    async with asyncio.timeout(300):
        while True:
            try:
                result = await gather_action(
                    hosts,
                    Shell,
                    command="cat /proc/sys/kernel/random/boot_id && uptime",
                )
            except HostConnectionError:
                await asyncio.sleep(5)
                continue

            lines = {
                name: output["stdout"].strip().splitlines()
                for name, output in result.items()
            }
            if all(lines[name][0] != old_boot_ids[name] for name in old_boot_ids):
                for name, output in lines.items():
                    print(f"{name}: {output[1]}")
                return
            await asyncio.sleep(5)


async def main() -> None:
    args = parse_args()
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    before = await gather_action(
        hosts, Shell, command="cat /proc/sys/kernel/random/boot_id"
    )
    old_boot_ids = {
        name: result["stdout"].strip() for name, result in before.items()
    }
    for name, boot_id in old_boot_ids.items():
        print(f"{name}: current boot ID {boot_id}")

    if not args.apply:
        print("Preview only; pass --apply --confirm-reboot to reboot.")
        return
    if not args.confirm_reboot:
        raise SystemExit("Refusing to reboot without --confirm-reboot")

    groups: dict[str, list] = {}
    for host in hosts:
        groups.setdefault(static_family(host), []).append(host)
    for family, group in groups.items():
        # Rebooting drops the SSH connection before the command returns, so the
        # expected disconnect is caught per family group; the escalation tool is
        # the group's own (sudo on Ubuntu/RedHat, doas on the sudo-less Alpine).
        try:
            await gather_action(group, Shell, command="reboot", **privilege_kwargs(family))
        except HostConnectionError as exc:
            print(f"Reboot disconnected a host: {exc}")

    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    await gather_action(hosts, WaitForConnection, timeout=300, retry=5)
    await wait_for_new_boot(hosts, old_boot_ids)


if __name__ == "__main__":
    asyncio.run(main())
