# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install Caddy on the real Ubuntu and RedHat inventory hosts.

This is the narrowest Caddy example: two requests only. It seeds EPEL on RedHat
through ``dnf.packages`` and then installs the Caddy package with
``caddy.packages(update=True)``. Nothing is configured or started, so it
isolates the install step the later examples build on, previewed by default via
``parse_apply_flag(__doc__)``.

Run it with::

    uv run python examples/articles/caddy/install.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, dnf, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from caddy_article_common import (
    EPEL_PACKAGES,
    INVENTORY,
    execute,
    is_redhat,
    is_ubuntu_or_redhat,
    parse_apply_flag,
)

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL on RedHat, then install the distribution package."""
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
