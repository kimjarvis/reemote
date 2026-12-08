# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage one keyed job in a root-owned system cron file."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)
from stage_jobs import SYSTEM_COMMAND

__all__ = ["CRON_PATH", "INVENTORY", "deploy", "main"]

CRON_PATH = "/etc/cron.d/reemote-crontab-article"


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        crontab.cron_file,
        name="Schedule root system job",
        path=CRON_PATH,
        command=SYSTEM_COMMAND,
        user="root",
        cron_name="article-system-backup",
        minute=30,
        hour=3,
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
