# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure the logrotate package is installed on every inventory host, via its family's manager.

Because logrotate sits in every family's default repository, the deploy selects
the manager from ``PACKAGE_MODULES[host.family]`` and elevates with
``privilege_kwargs(host.family)``, so a single ``op`` runs across the whole
fleet without a ``when`` guard -- no host is ever addressed by a package
manager it lacks.

Run it with::

    uv run python examples/articles/logrotate/install_package.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, apk, apt, dnf, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from logrotate_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)

__all__ = ["INVENTORY", "PACKAGES", "PACKAGE_MODULES", "deploy", "main"]

PACKAGES = ("logrotate",)

# The package manager per OS family: logrotate is in every family's default
# repository, only the manager differs. Selecting it from ``host.family`` is
# what lets one request run across the whole fleet without a ``when`` guard --
# a host is never addressed by a package manager it does not have.
PACKAGE_MODULES = {
    "Ubuntu": apt.packages,
    "RedHat": dnf.packages,
    "Alpine": apk.packages,
}


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install logrotate",
        packages=PACKAGES,
        **privilege_kwargs(host.family),
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
