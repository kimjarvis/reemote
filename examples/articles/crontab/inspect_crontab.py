# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read structured user-crontab and system-cron facts from real hosts.

No deploy is sent. After ``provision_cron`` it gathers the ``CrontabEntries``
fact for every host and the ``CronFileEntries`` fact for the article's
``/etc/cron.d`` file, printing each as JSON. Because a fact gather takes one
escalation spelling per host list, the elevated system-file read is issued once
per family group so sudo and doas hosts are each addressed correctly.

Run it with::

    uv run python examples/articles/crontab/inspect_crontab.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import CronFileEntries, CrontabEntries, Host, gather_fact

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, privilege_kwargs, provision_cron

__all__ = ["CRON_PATH", "INVENTORY", "main"]

CRON_PATH = "/etc/cron.d/reemote-crontab-article"


async def main() -> None:
    await provision_cron(INVENTORY)
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        user_tables = await gather_fact(hosts, CrontabEntries)
        # A fact gather takes one escalation spelling for its whole host list,
        # so the elevated system-file read is issued once per family group:
        # sudo on Ubuntu and RedHat, doas on the sudo-less Alpine host.
        groups: dict[str, list[Host]] = {}
        for host in hosts:
            groups.setdefault(host.family, []).append(host)
        system_files: dict[str, object] = {}
        for family, group in groups.items():
            system_files.update(
                await gather_fact(
                    group, CronFileEntries, CRON_PATH, **privilege_kwargs(family)
                )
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
