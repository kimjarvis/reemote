# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create a pair of symlinks and a same-filesystem hard link in the lab.

``files.install`` stages the root-owned release file, then two ``files.link``
requests create the ``current``/``enabled`` symlinks and a third with
``symbolic=False`` makes a same-filesystem hard link. All of these paths sit
under root, so every request elevates with ``privilege_kwargs`` and none needs
a family guard.

Run it with::

    uv run python examples/articles/files/files_links.py
"""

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
    load_inventory,
    parser,
    privilege_kwargs,
)


def deploy(host):
    # The release and its three link names all live under root, so every
    # request elevates -- with the tool this host's family actually ships.
    become = privilege_kwargs(host.family)
    yield op(files.install, name="Stage the lab release",
             content="release = 1\n", dest=RELEASE_FILE, mode="0644",
             user="root", group="root", **become)
    for path in LINKS:
        yield op(files.link, name=f"Link {path}", path=path, target=RELEASE_FILE,
                 user="root", group="root", **become)
    yield op(files.link, name="Hard-link the release", path=HARD_LINK,
             target=RELEASE_FILE, symbolic=False, **become)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
