# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove the article's system job and its dedicated environment file.

Two elevated requests retire the system-cron state: a ``crontab.cron_file``
with ``present=False`` unkeys the root job from ``/etc/cron.d/reemote-crontab-
article``, then ``files.file`` with ``present=False`` deletes the file itself.
The shared ``SYSTEM_COMMAND`` and ``CRON_PATH`` are imported from the staging
examples so removal targets exactly what was written, escalated via
``privilege_kwargs``.

Run it with::

    uv run python examples/articles/crontab/remove_system.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, files, op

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
from system_cron import CRON_PATH

__all__ = ["CRON_PATH", "INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        crontab.cron_file,
        name="Remove root system job",
        path=CRON_PATH,
        command=SYSTEM_COMMAND,
        user="root",
        cron_name="article-system-backup",
        present=False,
        **become,
    )
    yield op(
        files.file,
        name="Remove dedicated system cron environment",
        path=CRON_PATH,
        present=False,
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
