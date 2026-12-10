# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Compose a small EL web-server package baseline and explicitly start nginx.

Two ``dnf.packages`` requests lay down the runtime and build toolchain (nginx,
python3 and its -pip/-devel, gcc, postgresql-libs) and a diagnostic set
(sysstat, net-tools, strace, lsof), then a ``systemd.service`` request starts
nginx and enables it at boot. All three are ``sudo`` and guarded
``when=is_redhat``.

Run it with::

    uv run python examples/articles/dnf/dnf_article_server.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import dnf, op, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import execute, is_redhat, load_inventory, parser


def deploy(host):
    yield op(
        dnf.packages,
        name="Install the web application runtime and build tools",
        packages=("nginx", "python3", "python3-pip", "python3-devel", "gcc", "postgresql-libs"),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install diagnostic tools",
        packages=("sysstat", "net-tools", "strace", "lsof"),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        systemd.service,
        name="Start nginx and enable it at boot",
        service="nginx",
        running=True,
        enabled=True,
        sudo=True,
        when=is_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
