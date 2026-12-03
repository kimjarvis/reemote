# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Schedule recurring jobs in the connected Ubuntu user's crontab."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, execute, is_ubuntu, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        crontab.crontab,
        name="Record every ten minutes",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-record",
        minute="*/10",
        when=is_ubuntu,
    )
    yield op(
        crontab.crontab,
        name="Nightly backup",
        command="/tmp/reemote-crontab-article/backup.sh",
        cron_name="article-backup",
        minute=0,
        hour=2,
        when=is_ubuntu,
    )
    yield op(
        crontab.crontab,
        name="Weekday maintenance",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-weekday",
        minute=(0, 30),
        day_of_week=(1, 2, 3, 4, 5),
        when=is_ubuntu,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
