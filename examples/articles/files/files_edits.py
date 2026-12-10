# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Apply one pure text transform through direct upload and protected install.

A shared ``ensure_workers`` transform sets a single ``workers = 4`` directive
and drops duplicates. ``files.directory`` and ``files.edit`` run unprivileged
on the login-owned config, while ``files.transform`` (spool-and-install) and
``files.file`` converge the root-owned config using ``privilege_kwargs``, so
one deploy exercises both the unprivileged and elevated write paths without a
family test.

Run it with::

    uv run python examples/articles/files/files_edits.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    ROOT_CONFIG,
    USER_CONFIG,
    USER_DIR,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)


def ensure_workers(current: str | None) -> str:
    """Set one active workers directive, remove duplicates, retain other lines."""
    result = []
    found = False
    for line in (current or "").splitlines():
        key, separator, _ = line.strip().partition("=")
        if separator and key.strip() == "workers":
            if not found:
                result.append("workers = 4")
                found = True
        else:
            result.append(line)
    if not found:
        result.append("workers = 4")
    return "\n".join(result) + "\n"


def deploy(host):
    # The two login-owned requests need no elevation at all; the two protected
    # ones elevate with the family's tool, so one deploy covers every host.
    become = privilege_kwargs(host.family)
    yield op(files.directory, name="Prepare the login-writable directory",
             path=USER_DIR, mode="0755")
    yield op(files.edit, name="Edit the login-owned configuration",
             path=USER_CONFIG, transform=ensure_workers)
    yield op(files.transform, name="Transform the protected configuration",
             path=ROOT_CONFIG, transform=ensure_workers, mode="0600",
             user="root", group="root", **become)
    yield op(files.file, name="Keep the protected configuration private",
             path=ROOT_CONFIG, mode="0600", user="root", group="root",
             **become)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
