# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Use cron nicknames for daily and reboot jobs.

Instead of a five-field schedule, these two ``crontab.crontab`` requests pass
``special_time="@daily"`` and ``special_time="@reboot"``. The nickname is the
whole timing expression, so the operation writes ``@daily`` / ``@reboot`` lines
keyed by ``cron_name`` and the job still converges idempotently on re-run.

Run it with::

    uv run python examples/articles/crontab/special_time.py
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
        name="Daily record",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-daily",
        special_time="@daily",
    )
    yield op(
        crontab.crontab,
        name="Startup record",
        command="/tmp/reemote-crontab-article/startup.sh",
        cron_name="article-startup",
        special_time="@reboot",
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
