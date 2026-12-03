# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Step 5: turn the role's module loop into typed symlink requests."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from migrate_article_common import execute, parse_apply_flag
from migrate_configure import build_configure

__all__ = ["MODS", "deploy", "main"]

MODS = ("rewrite", "ssl")


def deploy(host: Host) -> Generator[OperationRequest]:
    """The same configure stream now enables two modules from a tuple."""
    yield from build_configure(mods=MODS)(host)


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
