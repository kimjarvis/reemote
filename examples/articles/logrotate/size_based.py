# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Own one size-based drop-in wholesale, then validate it with logrotate -d.

``files.install`` writes ``LARGE_DROPIN`` verbatim (a ``maxsize
5M``/``copytruncate``/``dateext`` stanza the operation does not model) at mode
``0644``, then ``logrotate.validate`` runs a ``logrotate -d`` dry check on it.
Both requests elevate with ``privilege_kwargs``.

Run it with::

    uv run python examples/articles/logrotate/size_based.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, logrotate, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from logrotate_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)
from stage_logs import LARGE_LOG

__all__ = ["INVENTORY", "LARGE_DROPIN", "LARGE_DROPIN_CONTENT", "deploy", "main"]

LARGE_DROPIN = "/etc/logrotate.d/reemote-logrotate-article-large"
LARGE_DROPIN_CONTENT = f"""# Managed by Reemote; this file is exclusively owned by size_based.py.
{LARGE_LOG} {{
    weekly
    maxsize 5M
    rotate 4
    compress
    delaycompress
    missingok
    notifempty
    copytruncate
    dateext
    dateformat -%Y%m%d
}}
"""


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        files.install,
        name="Install size-based drop-in",
        content=LARGE_DROPIN_CONTENT,
        dest=LARGE_DROPIN,
        user="root",
        group="root",
        mode="0644",
        **become,
    )
    yield op(
        logrotate.validate,
        name="Validate size-based drop-in",
        config_file=LARGE_DROPIN,
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
