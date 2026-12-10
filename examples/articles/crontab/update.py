# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Update a named job without creating a second entry.

A single ``crontab.crontab`` request reuses the ``article-maintenance`` name
seeded by ``seed_maintenance.py`` but points it at ``backup.sh`` at 04:15.
Because the entry is keyed by ``cron_name``, the operation rewrites the
existing line in place, and running it twice reports no change -- the
counterpart proof to the seed example.

Run it with::

    uv run python examples/articles/crontab/update.py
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
        name="Updated maintenance job",
        command="/tmp/reemote-crontab-article/backup.sh",
        cron_name="article-maintenance",
        minute=15,
        hour=4,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
