# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage the article's single application logrotate drop-in from typed arguments.

One ``logrotate.rule`` request owns ``APP_DROPIN`` for ``APP_LOG``, setting
daily frequency, ``rotate 14``, compress/delaycompress, missingok/notifempty, a
``create`` tuple and a ``postrotate`` reload script, all driven from typed
arguments rather than hand-written config. It elevates with
``privilege_kwargs(host.family)``.

Run it with::

    uv run python examples/articles/logrotate/app_rule.py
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
from stage_logs import APP_LOG, RELOAD_SCRIPT

__all__ = ["APP_DROPIN", "INVENTORY", "deploy", "main"]

APP_DROPIN = "/etc/logrotate.d/reemote-logrotate-article-app"


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        logrotate.rule,
        name="Rotate the app log daily",
        paths=(APP_LOG,),
        config_file=APP_DROPIN,
        frequency="daily",
        rotate=14,
        compress=True,
        delaycompress=True,
        missingok=True,
        notifempty=True,
        create=("0640", "root", "adm"),
        sharedscripts=True,
        postrotate=RELOAD_SCRIPT,
        **privilege_kwargs(host.family),
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
