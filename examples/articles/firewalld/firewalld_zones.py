# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create two lab zones, reload on change, then classify documentation subnets.

``firewalld.zone`` defines the two reserved zones targeting ``default``; a
``checkpoint`` plus a ``FirewalldZones`` fact then issues ``firewalld.reload``
only when a definition changed or a zone is missing from the runtime, before
``firewalld.source`` classifies the documentation ``SOURCES`` subnets into
them. Everything is ``sudo``/``when=is_ubuntu`` and gated through
``authorize_reload``.

Run it with::

    uv run python examples/articles/firewalld/firewalld_zones.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import changed_hosts, checkpoint, fact, firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    SOURCES,
    ZONES,
    authorize_reload,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from firewalld_install import provision


def build_deploy(*, force_reload=False):
    def deploy(host):
        if not is_ubuntu(host):
            return
        names = tuple(f"Define {zone}" for zone in ZONES)
        for zone, name in zip(ZONES, names):
            yield op(firewalld.zone, name=name, zone=zone, target="default",
                     description="Reserved for the Reemote firewalld article",
                     sudo=True, when=is_ubuntu)
        report = yield checkpoint("Zone definitions written")
        runtime = yield fact(firewalld.FirewalldZones)
        if (force_reload or host.name in changed_hosts(report, names)
                or any(zone not in runtime for zone in ZONES)):
            yield op(firewalld.reload, name="Load the lab zones", sudo=True, when=is_ubuntu)
        for zone, source in zip(ZONES, SOURCES):
            yield op(firewalld.source, name=f"Classify {source}", zone=zone,
                     source=source, sudo=True, when=is_ubuntu)
    return deploy


async def main(argv=None):
    cli = parser(__doc__, reloads=True)
    args = cli.parse_args(argv)
    authorize_reload(cli, args)
    return await execute(load_inventory(args.inventory),
                         build_deploy(force_reload=args.force_reload),
                         apply_changes=args.apply, provision=provision)


if __name__ == "__main__":
    asyncio.run(main())
