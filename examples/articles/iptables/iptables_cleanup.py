# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove only the reserved, unattached lab chains and the private article directory.

For every ``(version, table, chain)`` in ``CHAINS`` the deploy first issues
``iptables.flush``, a ``checkpoint`` once they are empty, then
``iptables.chain`` with ``present=False``, and finally ``files.directory``
removes the private ``LAB_DIR``. It targets only the article's reserved chains
and is ``sudo``/``when=is_ubuntu_or_redhat``, so a live policy is never
touched.

Run it with::

    uv run python examples/articles/iptables/iptables_cleanup.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, files, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    CHAINS,
    LAB_DIR,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    for version, table, chain in CHAINS:
        yield op(iptables.flush, name=f"Empty {chain}", chain=chain, table=table,
                 version=version, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="Lab chains are empty")
    for version, table, chain in CHAINS:
        yield op(iptables.chain, name=f"Remove {chain}", chain=chain, table=table,
                 version=version, present=False, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(files.directory, name="Remove the private lab directory", path=LAB_DIR,
             present=False, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
