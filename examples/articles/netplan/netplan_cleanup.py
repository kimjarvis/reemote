# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove every drop-in the netplan article manages."""

import asyncio
import sys
from pathlib import Path

from reemote import netplan, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from netplan_article_common import (
    MANAGED_DROPINS,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host):
    for path in MANAGED_DROPINS:
        yield op(
            netplan.absent,
            name=f"Remove {path.rsplit('/', 1)[-1]}",
            path=path,
            sudo=True,
            when=is_ubuntu,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
