# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the compliance script before configuring its weekly cron entry.

A single elevated ``files.install`` writes an executable
``/usr/local/bin/compliance-scan.sh`` that the cron entry in ``configure.py``
later schedules. Staging the script as its own example keeps the file contents
and their mode explicit and idempotent, and mirrors the article's ordering
rule: put the file a job depends in place before the job that runs it.

Run it with::

    uv run python examples/articles/alpine/stage_scan.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from alpine_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]

SCAN_SCRIPT = '#!/bin/sh\nprintf \'%s %s\\n\' "$(date -u +%FT%TZ)" "$(hostname)"\n'


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the executable consumed by ``configure.py``."""
    yield op(
        files.install,
        name="Install compliance scan",
        content=SCAN_SCRIPT,
        dest="/usr/local/bin/compliance-scan.sh",
        mode="0755",
        doas=True,
    )


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)
    await execute(deploy, apply_changes=apply_changes)


if __name__ == "__main__":
    asyncio.run(main())
