# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create directories and a non-truncating log file; --touch refreshes its mtime."""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    LOG_FILE,
    ROOT_DIR,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)


def build_deploy(*, touch=False):
    def deploy(host):
        for path in (ROOT_DIR, f"{ROOT_DIR}/logs"):
            yield op(files.directory, name=f"Ensure directory {path}",
                     path=path, mode="0755", user="root", group="root",
                     sudo=True, when=is_ubuntu)
        yield op(files.file, name="Ensure the lab log",
                 path=LOG_FILE, mode="0640", user="root", group="root",
                 touch=touch, sudo=True, when=is_ubuntu)
    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--touch", action="store_true", help="refresh timestamps on every apply")
    args = cli.parse_args(argv)
    return await execute(load_inventory(args.inventory), build_deploy(touch=args.touch),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
