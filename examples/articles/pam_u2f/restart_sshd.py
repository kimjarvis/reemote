# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Restart sshd only on the hosts whose second-factor requests actually changed."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    OperationRequest,
    changed_hosts,
    format_log,
    op,
    run,
    systemd,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from enable_sshd import INVENTORY, deploy as enable_sshd_deploy

__all__ = ["CHANGED_NAMES", "INVENTORY", "restart", "main"]

CHANGED_NAMES = (
    "Require U2F for sshd",
    "Require key plus second factor in sshd",
)


def restart(host: Host, notified: frozenset[str]) -> Generator[OperationRequest]:
    if host.name in notified:
        yield op(
            systemd.service,
            name="Restart sshd",
            service="sshd",
            running=None,
            restarted=True,
            sudo=True,
        )


async def main() -> None:
    _, report, _hosts = await run(INVENTORY, enable_sshd_deploy)
    assert report is not None
    print(format_log(report))

    notified = changed_hosts(report, CHANGED_NAMES)
    if not notified:
        print("SSH second factor unchanged; no restart needed")
        return

    _, restart_report, _ = await run(INVENTORY, lambda host: restart(host, notified))
    assert restart_report is not None
    print(format_log(restart_report))


if __name__ == "__main__":
    asyncio.run(main())
