# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Step 1: translate the Apache role's package tasks into two requests.

The two-op deploy issues ``apt.update`` with a ``cache_valid_time=3600``
(mirroring the role's one-hour window) then ``apt.packages`` for apache2 and
apache2-utils, both ``sudo``. It is the literal first translation of the
Ansible Apache role's package tasks.

Run it with::

    uv run python examples/articles/migrate/migrate_install.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, apt, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from migrate_article_common import execute, parse_apply_flag

__all__ = ["deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    """Refresh apt metadata within the role's one-hour cache window."""
    yield op(
        apt.update,
        name="Update apt cache",
        cache_valid_time=3600,
        sudo=True,
    )
    yield op(
        apt.packages,
        name="Install Apache",
        packages=("apache2", "apache2-utils"),
        sudo=True,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
