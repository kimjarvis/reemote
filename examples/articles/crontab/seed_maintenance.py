# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Seed the original named job that update.py changes in place.

A single ``crontab.crontab`` request installs the ``article-maintenance`` job
at 03:00 running ``record.sh``. It exists only so ``update.py`` can be shown
rewriting the same ``cron_name`` to a new time and command -- proof that keying
by name updates rather than duplicates an entry.

Run it with::

    uv run python examples/articles/crontab/seed_maintenance.py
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
        name="Original maintenance job",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-maintenance",
        minute=0,
        hour=3,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
