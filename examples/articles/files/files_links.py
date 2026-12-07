# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create a pair of symlinks and a same-filesystem hard link in the lab."""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    HARD_LINK,
    LINKS,
    RELEASE_FILE,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(files.install, name="Stage the lab release",
             content="release = 1\n", dest=RELEASE_FILE, mode="0644",
             user="root", group="root", sudo=True, when=is_ubuntu)
    for path in LINKS:
        yield op(files.link, name=f"Link {path}", path=path, target=RELEASE_FILE,
                 user="root", group="root", sudo=True, when=is_ubuntu)
    yield op(files.link, name="Hard-link the release", path=HARD_LINK,
             target=RELEASE_FILE, symbolic=False, sudo=True, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
