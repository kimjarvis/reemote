# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove named jobs from the connected user's crontab.

The deploy yields six ``crontab.crontab`` requests with ``present=False``, one
per article job name, so each entry is deleted by its ``cron_name`` without
matching unrelated lines. Jobs that are already absent plan no change, making
the removal safe to repeat, and it needs no elevation because it edits the
connected user's own crontab.

Run it with::

    uv run python examples/articles/crontab/remove.py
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
        )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
