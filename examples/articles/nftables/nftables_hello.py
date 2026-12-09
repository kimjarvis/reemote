# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two operations against persistent firewall hosts.

The article's baseline pair of ``files.install`` requests writes a greeting and
the host name under ``/tmp``, each guarded ``when=is_nftables_host`` so they
skip the Alpine demo host whose kernel cannot load ``nf_tables`` at all. It
runs through the shared ``execute``, which previews the plan and applies only
on ``--apply``.

Run it with::

    uv run python examples/articles/nftables/nftables_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    execute,
    is_nftables_host,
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
        when=is_nftables_host,
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
