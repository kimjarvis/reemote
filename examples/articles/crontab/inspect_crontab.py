# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read structured user-crontab and system-cron facts from real hosts."""

import asyncio
import json
import sys
from pathlib import Path

from reemote import CronFileEntries, CrontabEntries, Host, gather_fact

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY

__all__ = ["CRON_PATH", "INVENTORY", "main"]

CRON_PATH = "/etc/cron.d/reemote-crontab-article"


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        user_tables = await gather_fact(hosts, CrontabEntries)
        system_files = await gather_fact(
            hosts, CronFileEntries, CRON_PATH, sudo=True
        )
        for host in hosts:
            print(f"== {host.name}: user crontab ==")
            print(json.dumps(user_tables[host.name], indent=2))
            print(f"== {host.name}: /etc/cron.d/reemote-crontab-article ==")
            print(json.dumps(system_files[host.name], indent=2))
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
