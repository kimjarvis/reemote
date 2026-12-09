# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy three per-application logrotate drop-ins from one typed rule table.

``RULES`` is a table of ``(basename, log, frequency, rotate, mode)`` entries
for the api, worker and proxy logs; the deploy loops it, emitting one
``logrotate.rule`` request per row with the shared
compress/missingok/postrotate options and that row's schedule and ``create``
mode. Every request elevates with ``privilege_kwargs``.

Run it with::

    uv run python examples/articles/logrotate/multi_app.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, logrotate, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from logrotate_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)
from stage_logs import API_LOG, PROXY_LOG, RELOAD_SCRIPT, WORKER_LOG

__all__ = ["DROPIN_DIR", "INVENTORY", "RULES", "deploy", "main"]

DROPIN_DIR = "/etc/logrotate.d"

# config file, log path, frequency, retention count and create mode per entry.
RULES = (
    ("reemote-logrotate-article-api", API_LOG, "daily", 14, "0640"),
    ("reemote-logrotate-article-worker", WORKER_LOG, "weekly", 8, "0640"),
    ("reemote-logrotate-article-proxy", PROXY_LOG, "daily", 7, "0600"),
)


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    for basename, path, frequency, rotate, mode in RULES:
        yield op(
            logrotate.rule,
            name=f"Rotate {basename.rsplit('-', 1)[-1]} {frequency}",
            paths=(path,),
            config_file=f"{DROPIN_DIR}/{basename}",
            frequency=frequency,
            rotate=rotate,
            compress=True,
            delaycompress=True,
            missingok=True,
            notifempty=True,
            create=(mode, "root", "adm"),
            sharedscripts=True,
            postrotate=RELOAD_SCRIPT,
            **become,
        )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
