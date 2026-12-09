# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Edit single assignments inside a drop-in with ``sysctl_d.setting``.

The example manages two inotify limits in ``/etc/sysctl.d/99-reemote-fs.conf``
with the keyed counterpart of ``sysctl_d.file``. Where ``file`` owns the whole
document, ``setting`` edits one assignment and keeps everything else: a private
raw-content fact reads the file's text, the operation replaces the key's first
active line (collapsing duplicates, appending it when missing), and unrelated
lines and comments survive untouched. That is the shape an override on someone
else's file has to take — this is also exactly how the operation would edit a
single key inside the vendor-maintained ``/etc/sysctl.conf``.

Both requests reload the file after a changed edit with a scoped ``sysctl -p``,
so raising the inotify watch limit takes effect immediately for anything that
re-creates its watches; already-running watchers keep their old limit until they
restart. The requests share one file, so the second edit reads the state the
first installed and the pair converges on the next run with no commands at all.

Run it with::

    uv run python examples/articles/sysctl/sysctl_dropin_edit.py
    uv run python examples/articles/sysctl/sysctl_dropin_edit.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, sysctl_d

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sysctl_article_common import (
    FS_DROPIN,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)

INOTIFY_LIMITS = (
    ("fs.inotify.max_user_watches", 524288),
    ("fs.inotify.max_user_instances", 1024),
)


def deploy(host):
    become = privilege_kwargs(host.family)
    for key, value in INOTIFY_LIMITS:
        yield op(
            sysctl_d.setting,
            name=f"Ensure {key}",
            file=FS_DROPIN,
            key=key,
            value=value,
            **become,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
