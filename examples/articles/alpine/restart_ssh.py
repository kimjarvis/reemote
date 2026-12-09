# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Harden SSH and restart sshd only on hosts whose configuration changed.

The example shows a changed-host handler across two deploys. The first yields
the same ``files.transform`` hardening as ``configure.py``; the resulting
report is filtered through ``changed_hosts(report, ("Harden SSH",))`` and the
second deploy restarts sshd via ``openrc.service`` for exactly those hosts.
When the transform is a no-op nothing is restarted, so an unchanged host is
never bounced.

Run it with::

    uv run python examples/articles/alpine/restart_ssh.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    OperationRequest,
    changed_hosts,
    files,
    op,
    openrc,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from alpine_article_common import INVENTORY, execute, parse_apply_flag
from configure import harden_ssh

__all__ = ["INVENTORY", "harden", "main", "restart"]


def harden(host: Host) -> Generator[OperationRequest]:
    """Apply the same protected SSH transform as ``configure.py``."""
    yield op(
        files.transform,
        name="Harden SSH",
        path="/etc/ssh/sshd_config",
        transform=harden_ssh,
        mode="0644",
        doas=True,
    )


def restart(host: Host, notified: frozenset[str]) -> Generator[OperationRequest]:
    """Restart sshd only for a host named in the immutable notification set."""
    if host.name in notified:
        yield op(
            openrc.service,
            name="Restart sshd",
            service="sshd",
            running=True,
            restarted=True,
            doas=True,
        )


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)
    report = await execute(harden, apply_changes=apply_changes)
    if report is None:
        return

    notified = changed_hosts(report, ("Harden SSH",))
    if not notified:
        print("\nSSH configuration unchanged; no restart needed")
        return

    await execute(
        lambda host: restart(host, notified),
        apply_changes=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
