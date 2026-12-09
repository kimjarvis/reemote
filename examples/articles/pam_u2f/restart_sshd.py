# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Restart sshd only on the hosts whose second-factor requests actually changed.

It previews ``enable_sshd``'s deploy, applies it only under ``--apply``, then
``changed_hosts`` over the two second-factor request names yields exactly the
hosts that changed, and a second ``run`` restarts sshd for those alone through
``systemd.service``. The restart is guarded ``when=is_systemd_host`` because
OpenRC Alpine hosts carry no unit to restart.

Run it with::

    uv run python examples/articles/pam_u2f/restart_sshd.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    OperationRequest,
    changed_hosts,
    format_log,
    format_plan,
    op,
    run,
    systemd,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from enable_sshd import INVENTORY
from enable_sshd import deploy as enable_sshd_deploy
from pam_u2f_article_common import is_systemd_host, parse_apply_flag, privilege_kwargs

__all__ = ["CHANGED_NAMES", "INVENTORY", "main", "restart"]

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
            **privilege_kwargs(host.family),
            # OpenRC Alpine hosts carry no systemd unit to restart -- a
            # capability block, not a missing package.
            when=is_systemd_host,
        )


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)

    plans, _report, _hosts = await run(INVENTORY, enable_sshd_deploy, dry=True)
    print("== Dry run ==")
    print(format_plan(plans))
    if not apply_changes:
        print("\nPreview only; pass --apply to change the host.")
        return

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
