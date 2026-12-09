# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Schedule recurring jobs in the connected user's crontab.

Three ``crontab.crontab`` requests demonstrate the schedule vocabulary: a
``minute="*/10"`` step, a fixed ``hour=2, minute=0`` nightly job, and a weekday
job built from ``minute=(0, 30)`` and ``day_of_week=(1..5)`` tuples. Each is
keyed by ``cron_name`` so re-running updates the entry in place instead of
appending a duplicate.

Run it with::

    uv run python examples/articles/crontab/schedule.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        crontab.crontab,
        name="Record every ten minutes",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-record",
        minute="*/10",
    )
    yield op(
        crontab.crontab,
        name="Nightly backup",
        command="/tmp/reemote-crontab-article/backup.sh",
        cron_name="article-backup",
        minute=0,
        hour=2,
    )
    yield op(
        crontab.crontab,
        name="Weekday maintenance",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-weekday",
        minute=(0, 30),
        day_of_week=(1, 2, 3, 4, 5),
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
