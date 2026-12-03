# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add a WebAssembly target to Ubuntu's rustup-managed stable toolchain."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, op, rustup

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from rust_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]

TARGETS = ("wasm32-unknown-unknown",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Only Ubuntu has rustup in this inventory; RedHat uses distro packages."""
    if host.family == "Ubuntu":
        yield op(
            rustup.targets,
            name="Add WebAssembly target",
            targets=TARGETS,
            toolchain="stable",
        )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
