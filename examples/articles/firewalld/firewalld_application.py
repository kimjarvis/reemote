# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Define an application port bundle, reload on change, publish to both zones.

``firewalld.service`` defines the ``reemote-app`` bundle exposing
``APP_PORTS``; a ``checkpoint`` plus ``changed_hosts`` then issues
``firewalld.reload`` only when the definition actually changed (or under
``--force-reload``), before ``firewalld.zone_service`` publishes it into both
``ZONES``. Everything is ``sudo``/``when=is_ubuntu`` and guarded through
``authorize_reload``, which demands ``--allow-reload`` with ``--apply``.

Run it with::

    uv run python examples/articles/firewalld/firewalld_application.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import changed_hosts, checkpoint, firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    APP_PORTS,
    SERVICE,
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
        yield op(firewalld.service, name="Define the application", service=SERVICE,
                 ports=APP_PORTS, short="Reemote application",
                 description="Application listeners for the firewalld article",
                 sudo=True, when=is_ubuntu)
        report = yield checkpoint("Application definition written")
        if force_reload or host.name in changed_hosts(report, ("Define the application",)):
            yield op(firewalld.reload, name="Load the application definition",
                     sudo=True, when=is_ubuntu)
        for zone in ZONES:
            yield op(firewalld.zone_service, name=f"Publish the application in {zone}",
                     zone=zone, service=SERVICE, sudo=True, when=is_ubuntu)
    return deploy


async def main(argv=None):
    cli = parser(__doc__, reloads=True)
    args = cli.parse_args(argv)
    authorize_reload(cli, args)
    return await execute(load_inventory(args.inventory),
                         build_deploy(force_reload=args.force_reload),
                         apply_changes=args.apply, provision=provision, required_zones=ZONES)


if __name__ == "__main__":
    asyncio.run(main())
