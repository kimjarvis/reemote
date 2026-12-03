# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Force one immediate rotation of the article's app drop-in with logrotate -vf.

This operation is intentionally non-idempotent: every applied pass rotates the
matching log files again, regardless of the schedule or the status file. Run it
only where an immediate rotation is intended, as a manual verification step
after the rules have converged.
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, logrotate, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from app_rule import APP_DROPIN
from logrotate_article_common import INVENTORY, execute, is_ubuntu, parse_apply_flag

__all__ = ["APP_DROPIN", "INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        logrotate.rotate,
        name="Force rotation of the app log",
        config_file=APP_DROPIN,
        sudo=True,
        when=is_ubuntu,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
