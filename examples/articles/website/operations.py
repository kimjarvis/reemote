# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather a typed fact, then create or remove a file on the Ubuntu and RedHat hosts.

It first ``gather_fact``-s ``server.LinuxName`` across the hosts and prints
each distribution, then, depending on a ``--remove`` flag, deploys either
``create_file`` or ``remove_file`` -- a single ``files.file`` request toggling
the example file's presence. The write previews and applies through the shared
``execute`` under ``--apply``.

Run it with::

    uv run python examples/articles/website/operations.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, gather_fact, op, server

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from website_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "create_file", "main", "remove_file"]


def create_file(host: Host) -> Generator[OperationRequest]:
    """Ensure the example file exists."""
    yield op(
        files.file,
        name="Create hello file",
        path="/tmp/reemote-hello.txt",
        present=True,
    )


def remove_file(host: Host) -> Generator[OperationRequest]:
    """Ensure the example file is absent."""
    yield op(
        files.file,
        name="Remove hello file",
        path="/tmp/reemote-hello.txt",
        present=False,
    )


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        names = await gather_fact(hosts, server.LinuxName)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, distribution in names.items():
        print(f"{name}: {distribution}")

    remove = "--remove" in sys.argv[1:]
    if remove:
        sys.argv.remove("--remove")
    await execute(
        remove_file if remove else create_file,
        apply_changes=parse_apply_flag(__doc__),
    )


if __name__ == "__main__":
    asyncio.run(main())
