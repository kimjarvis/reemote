# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create directories and a non-truncating log file; --touch refreshes its mtime.

``build_deploy`` ensures the root-owned lab directory and its ``logs``
subdirectory with ``files.directory`` and an ``files.file`` log (mode ``0640``)
that never truncates, optionally ``touch``-ing its timestamp on each apply. The
directories live under root, so every request elevates with
``privilege_kwargs(host.family)`` rather than a family test.

Run it with::

    uv run python examples/articles/files/files_layout.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    LOG_FILE,
    ROOT_DIR,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)


def build_deploy(*, touch=False):
    def deploy(host):
        # Both directories and the log live under root, so each request needs
        # elevation -- but not a family test: the tool comes from the host's
        # own family, sudo on Ubuntu and RedHat, doas on the sudo-less Alpine.
        become = privilege_kwargs(host.family)
        for path in (ROOT_DIR, f"{ROOT_DIR}/logs"):
            yield op(files.directory, name=f"Ensure directory {path}",
                     path=path, mode="0755", user="root", group="root",
                     **become)
        yield op(files.file, name="Ensure the lab log",
                 path=LOG_FILE, mode="0640", user="root", group="root",
                 touch=touch, **become)
    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--touch", action="store_true", help="refresh timestamps on every apply")
    args = cli.parse_args(argv)
    return await execute(load_inventory(args.inventory), build_deploy(touch=args.touch),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
