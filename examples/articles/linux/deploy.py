# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Preview and apply package deploys using static group and per-host data."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, apt, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from linux_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "host_packages", "is_server", "main", "server_packages"]


def is_server(host: Host) -> bool:
    """A stable static predicate, safe in both execution phases."""
    return host.group == "servers"


def server_packages(host: Host) -> Generator[OperationRequest]:
    """Install packages only on hosts in the servers group."""
    yield op(
        apt.packages,
        name="Install tmux and vim",
        packages=("tmux", "vim"),
        sudo=True,
        when=is_server,
    )


def host_packages(host: Host) -> Generator[OperationRequest]:
    """Install the immutable package tuple carried by this host."""
    yield op(
        apt.packages,
        name="Install host packages",
        packages=host.extra["packages"],
        sudo=True,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """The basic package deploy, identical in prepare and apply."""
    yield op(
        apt.packages,
        name="Install packages",
        packages=("tmux", "vim"),
        sudo=True,
    )


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)
    await execute(deploy, apply_changes=apply_changes)


if __name__ == "__main__":
    asyncio.run(main())
