# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the fd-find and bat crates globally with Cargo."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, cargo, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from rust_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]

CRATES = ("fd-find", "bat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install into the connecting user's Cargo home, without elevation."""
    yield op(
        cargo.packages,
        name="Install fd-find and bat",
        packages=CRATES,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
