# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install uv through Snap on systemd-based Ubuntu servers.

Three dependency-ordered stages bring up the tool: ``apt.packages`` installs
snapd and CA certificates, ``systemd.service`` enables and starts the snap
socket, then ``snap.package`` installs the classic uv snap. Each is
``sudo``/``when=is_ubuntu`` and runs through the stage-aware ``execute`` so a
preview stops at whichever stage still needs to change.

Run it with::

    uv run python examples/articles/uv/uv_bootstrap.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, op, snap, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import execute, is_ubuntu, load_inventory, parser


def install_snapd(host):
    yield op(apt.packages, name="Install snapd and CA certificates",
             packages=("snapd", "ca-certificates"), sudo=True, when=is_ubuntu)


def start_snapd(host):
    yield op(systemd.service, name="Enable the Snap socket",
             service="snapd.socket", running=True, enabled=True,
             sudo=True, when=is_ubuntu)


def deploy(host):
    yield op(snap.package, name="Install uv", packages=("astral-uv",),
             classic=True, sudo=True, when=is_ubuntu)


STAGES = (("snapd packages", install_snapd), ("snapd socket", start_snapd), ("uv", deploy))


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), STAGES, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
