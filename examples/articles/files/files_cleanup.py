# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove only this lab's two dedicated trees. Preview before using --apply.

The deploy tears down only the lab: ``files.link`` with ``present=False`` for
the two symlink names, ``files.file`` for the log, then ``files.directory`` for
``ROOT_DIR`` and ``USER_DIR``. Removal is the phase that always needs
elevation, so each request carries ``privilege_kwargs(host.family)`` and no
family guard, letting one deploy clean every host.

Run it with::

    uv run python examples/articles/files/files_cleanup.py
"""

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
    load_inventory,
    parser,
    privilege_kwargs,
)


def deploy(host):
    # Removal is the one phase every request needs elevation for -- the lab
    # holds root-owned paths -- and each family is elevated with its own tool.
    become = privilege_kwargs(host.family)
    for path in LINKS:
        yield op(files.link, name=f"Remove lab link {path}",
                 path=path, present=False, **become)
    yield op(files.file, name="Remove the lab log",
             path=LOG_FILE, present=False, **become)
    for path in (ROOT_DIR, USER_DIR):
        yield op(files.directory, name=f"Remove lab tree {path}",
                 path=path, present=False, **become)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
