# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and enable firewalld, the prerequisite every daemon row converges.

The deploy is two waves -- ``apt.packages`` for the daemon, a ``checkpoint``
once the package exists, then ``systemd.service`` to start and enable it -- all
``sudo``/``when=is_ubuntu``. Its ``provision`` coroutine is handed to every
other script's ``execute`` so the prerequisite runs (idempotently, planning
nothing on a converged host) ahead of their previews.

Run it with::

    uv run python examples/articles/firewalld/firewalld_install.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, checkpoint, op, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    converge,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host):
    if not is_ubuntu(host):
        return
    yield op(apt.packages, name="Install firewalld", packages=("firewalld",),
             sudo=True, when=is_ubuntu)
    yield checkpoint("Package installed; service is now available")
    yield op(systemd.service, name="Start and enable firewalld", service="firewalld",
             running=True, enabled=True, sudo=True, when=is_ubuntu)


async def provision(inventory):
    """Bring up the daemon the other scripts read, ahead of their previews.

    Each script that runs ``firewall-cmd`` passes this function to ``execute`` as
    its ``provision`` argument, so the prerequisite is visible at the call site and
    the same two waves ``main`` applies converge the host first. Both are
    idempotent: a host that already has the package and a running, enabled daemon
    plans and sends nothing, so the cost on a converged lab is two fact reads.
    """
    await converge(inventory, deploy)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
