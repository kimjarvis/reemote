# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the article's baseline packages on the real Alpine host with apk.

The deploy refreshes the apk index with ``apk.update`` and then ensures the
administration set (OpenRC, bash, curl, git, vim, jq, unzip, iptables) through
``apk.packages``. Every request is marked ``doas=True`` because Alpine package
management is root-owned, and the shared ``alpine_article_common.execute``
previews the plan by default so nothing is installed until ``--apply`` is
given.

Run it with::

    uv run python examples/articles/alpine/bootstrap.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, apk, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from alpine_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]

BASELINE_PACKAGES = (
    "openrc",
    "bash",
    "curl",
    "git",
    "vim",
    "jq",
    "unzip",
    "iptables",
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Refresh apk metadata and ensure the administration packages exist."""
    yield op(
        apk.update,
        name="Refresh apk indexes",
        no_cache=True,
        doas=True,
    )
    yield op(
        apk.packages,
        name="Install OpenRC and administration tools",
        packages=BASELINE_PACKAGES,
        no_cache=True,
        doas=True,
    )


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)
    await execute(deploy, apply_changes=apply_changes)


if __name__ == "__main__":
    asyncio.run(main())
