# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two writes on persistent Ubuntu and RedHat SSH hosts.

The pair is ``files.directory`` for the root-owned ``LAB_DIR`` (mode ``0700``)
then two ``files.install`` requests writing a greeting and the host name at
mode ``0600``, all ``sudo``/``when=is_ubuntu_or_redhat``. It calls ``execute``
with ``needs_iptables=False`` because it runs no ``iptables`` command, so no
firewall prerequisite is converged.

Run it with::

    uv run python examples/articles/iptables/iptables_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    LAB_DIR,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(files.directory, name="Create the private lab directory", path=LAB_DIR,
             user="root", group="root", mode="0700", sudo=True, when=is_ubuntu_or_redhat)
    yield op(files.install, name="Write a greeting", content="Hello from reemote!\n",
             dest=f"{LAB_DIR}/hello.txt", mode="0600", sudo=True, when=is_ubuntu_or_redhat)
    yield op(files.install, name="Record the host name", content=f"written on {host.name}\n",
             dest=f"{LAB_DIR}/host.txt", mode="0600", sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply,
                         needs_iptables=False)


if __name__ == "__main__":
    asyncio.run(main())
