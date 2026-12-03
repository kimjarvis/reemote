# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove named jobs from the connected Ubuntu user's crontab."""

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
    for name, command in (
        ("article-record", "/tmp/reemote-crontab-article/record.sh"),
        ("article-backup", "/tmp/reemote-crontab-article/backup.sh"),
        ("article-weekday", "/tmp/reemote-crontab-article/record.sh"),
        ("article-daily", "/tmp/reemote-crontab-article/record.sh"),
        ("article-startup", "/tmp/reemote-crontab-article/startup.sh"),
        ("article-maintenance", "/tmp/reemote-crontab-article/backup.sh"),
    ):
        yield op(
            crontab.crontab,
            name=f"Remove {name}",
            command=command,
            cron_name=name,
            present=False,
            when=is_ubuntu,
        )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
