# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Own a dedicated system cron file containing environment settings and one job.

Rather than keying a single line, this example writes the whole
``/etc/cron.d/reemote-crontab-article`` file with one elevated
``files.install``: SHELL, PATH, an empty MAILTO and a ``reemote-name`` marker
line plus a root job at 45 minutes past the hour. Owning the file wholesale
makes the environment block itself idempotent, and ``privilege_kwargs`` picks
sudo or doas per host family.

Run it with::

    uv run python examples/articles/crontab/environment.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op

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

__all__ = ["CRON_ENV", "CRON_PATH", "INVENTORY", "deploy", "main"]

CRON_PATH = "/etc/cron.d/reemote-crontab-article"
CRON_ENV = (
    "# Environment for the Reemote crontab article; this file is exclusively managed here.\n"
    "SHELL=/bin/sh\n"
    "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
    'MAILTO=""\n'
    "# reemote-name=article-whole-file-backup\n"
    f"0 45 * * * root {SYSTEM_COMMAND}\n"
)


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        files.install,
        name="Install complete system cron file",
        content=CRON_ENV,
        dest=CRON_PATH,
        mode="0644",
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
