# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install tmux and vim idempotently, with a family-aware package deploy.

``install_packages`` reads each host's static family to select the manager from
``INSTALLERS`` and the escalator from ``privilege_kwargs``, so a single request
runs fleet-wide without a ``when`` guard, while ``deploy`` is the Ubuntu
``apt.packages`` spelling used by the introduction. The chosen deploy runs
through ``execute`` preview/apply.

Run it with::

    uv run python examples/articles/linux/packages.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, apk, apt, dnf, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from linux_article_common import INVENTORY, execute, parse_apply_flag, privilege_kwargs

__all__ = ["INVENTORY", "PACKAGES", "deploy", "host_family", "install_packages", "main"]

PACKAGES = ("tmux", "vim")
INSTALLERS = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}


def host_family(host: Host) -> str:
    """Read the static family from current Reemote or published 0.1.4."""
    return getattr(host, "family", None) or host.extra["family"]


def install_packages(host: Host) -> Generator[OperationRequest]:
    """Select the package manager and escalator from static inventory data, never a live fact."""
    family = host_family(host)
    yield op(
        INSTALLERS[family],
        name="Install tmux and vim",
        packages=PACKAGES,
        **privilege_kwargs(family),
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """The Ubuntu/Debian-specific form used by the introductory package example."""
    yield op(
        apt.packages,
        name="Install tmux and vim",
        packages=PACKAGES,
        sudo=True,
    )


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)
    await execute(install_packages, apply_changes=apply_changes)


if __name__ == "__main__":
    asyncio.run(main())
