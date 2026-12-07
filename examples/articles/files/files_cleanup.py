# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove only this lab's two dedicated trees. Preview before using --apply."""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    LINKS,
    LOG_FILE,
    ROOT_DIR,
    USER_DIR,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host):
    for path in LINKS:
        yield op(files.link, name=f"Remove lab link {path}",
                 path=path, present=False, sudo=True, when=is_ubuntu)
    yield op(files.file, name="Remove the lab log",
             path=LOG_FILE, present=False, sudo=True, when=is_ubuntu)
    for path in (ROOT_DIR, USER_DIR):
        yield op(files.directory, name=f"Remove lab tree {path}",
                 path=path, present=False, sudo=True, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
