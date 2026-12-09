# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Step 6: replace Ansible notify/restart with checkpoint and service_handler.

The deploy runs the ``migrate_modules`` configure stream, then a ``checkpoint``
closes that wave so ``changed_hosts`` over the ``NOTIFYING`` request names
yields exactly the hosts that changed, and ``service_handler(notified,
("apache2",), action="restarted")`` restarts only those. It runs through
``execute_waves`` so the barrier is honoured.

Run it with::

    uv run python examples/articles/migrate/migrate_handler.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, changed_hosts
from reemote.handlers import service_handler
from reemote.stages import StageItem, checkpoint

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from migrate_article_common import execute_waves, parse_apply_flag
from migrate_modules import MODS
from migrate_modules import deploy as configure

__all__ = ["NOTIFYING", "deploy", "main"]

NOTIFYING = (
    "Set Apache listen port",
    "Set ports.conf mode",
    "Install Apache vhost",
    "Enable Apache vhost",
    *(f"Enable Apache mod {mod}" for mod in MODS),
)


def deploy(host: Host) -> Generator[StageItem]:
    """Configure, close that wave, and restart only hosts that changed."""
    yield from configure(host)
    report = yield checkpoint("configure done")
    notified = changed_hosts(report, NOTIFYING)
    yield from service_handler(notified, ("apache2",), action="restarted")(host)


async def main() -> None:
    await execute_waves(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
