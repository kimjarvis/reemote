# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Preview and apply package deploys using static tags and per-host data."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from linux_article_common import (
    INVENTORY,
    PACKAGE_OPERATIONS,
    execute,
    parse_apply_flag,
    privilege_kwargs,
    static_family,
)

__all__ = ["INVENTORY", "deploy", "host_packages", "is_server", "main", "server_packages"]


def is_server(host: Host) -> bool:
    """A stable static predicate, safe in both execution phases."""
    return "servers" in host.tags


def server_packages(host: Host) -> Generator[OperationRequest]:
    """Install packages only on hosts tagged ``servers``, with the family tool."""
    family = static_family(host)
    yield op(
        PACKAGE_OPERATIONS[family],
        name="Install tmux and vim",
        packages=("tmux", "vim"),
        when=is_server,
        **privilege_kwargs(family),
    )


def host_packages(host: Host) -> Generator[OperationRequest]:
    """Install the immutable package tuple carried by this host."""
    family = static_family(host)
    yield op(
        PACKAGE_OPERATIONS[family],
        name="Install host packages",
        packages=host.extra["packages"],
        **privilege_kwargs(family),
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """The basic family-aware package deploy, identical in prepare and apply."""
    family = static_family(host)
    yield op(
        PACKAGE_OPERATIONS[family],
        name="Install packages",
        packages=("tmux", "vim"),
        **privilege_kwargs(family),
    )


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)
    await execute(deploy, apply_changes=apply_changes)


if __name__ == "__main__":
    asyncio.run(main())
