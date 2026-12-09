# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Save both live rulesets to private snapshots without installing a boot loader.

``files.directory`` protects ``LAB_DIR`` at mode ``0700``, a ``checkpoint``
precedes the writes, then two ``iptables.save`` requests persist the IPv4 and
IPv6 rulesets to ``SNAPSHOT4``/``SNAPSHOT6``. It deliberately installs no
persistence service so the snapshot is just a reviewable file; requests are
``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_snapshot.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, files, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    LAB_DIR,
    SNAPSHOT4,
    SNAPSHOT6,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(files.directory, name="Protect the snapshot directory", path=LAB_DIR,
             user="root", group="root", mode="0700", sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="Snapshot directory exists")
    for version, path in ((4, SNAPSHOT4), (6, SNAPSHOT6)):
        yield op(iptables.save, name=f"Save IPv{version} rules", path=path, version=version,
                 sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
