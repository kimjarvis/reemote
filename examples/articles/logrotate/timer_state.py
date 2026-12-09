# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Converge the logrotate systemd timer to running and boot-enabled state.

One ``logrotate.service`` request reconciles the ``logrotate.timer`` unit to
``running=True``/``enabled=True`` with ``privilege_kwargs`` elevation. It is
guarded ``when=is_systemd_host`` because that timer is a systemd unit the
OpenRC Alpine demo hosts lack -- a capability block, not a missing package.

Run it with::

    uv run python examples/articles/logrotate/timer_state.py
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
    is_systemd_host,
    parse_apply_flag,
    privilege_kwargs,
)

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        logrotate.service,
        name="Ensure logrotate timer runs at boot",
        running=True,
        enabled=True,
        **privilege_kwargs(host.family),
        # logrotate.timer is a systemd unit; the OpenRC Alpine hosts schedule
        # through cron and carry no systemctl, so this one operation cannot run
        # there -- a capability block, not a missing package.
        when=is_systemd_host,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
