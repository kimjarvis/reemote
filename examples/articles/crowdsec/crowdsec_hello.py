# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Preview/apply the canonical greeting against the fleet's SSH hosts.

The article's canonical two-operation pair -- two ``files.install`` requests
writing a greeting and the host name under ``/tmp`` -- each guarded by
``when=eligible`` so only the tagged fleet hosts participate. It runs through
the shared ``execute``, which previews the plan and applies only on
``--apply``.

Run it with::

    uv run python examples/articles/crowdsec/crowdsec_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import eligible, execute, load_inventory, parser


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
        when=eligible,
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
        when=eligible,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
