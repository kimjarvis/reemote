# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two operations against persistent Ubuntu and RedHat SSH hosts.

Two ``files.install`` requests write a greeting and the host name under
``/tmp`` at mode ``0644``, each guarded ``when=is_ubuntu_or_redhat`` so the
OpenRC Alpine demo host is skipped. It runs through the shared preview-first
``execute`` with a ``--apply`` opt-in.

Run it with::

    uv run python examples/articles/systemd_networkd/systemd_networkd_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from systemd_networkd_article_common import (
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
