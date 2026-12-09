# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Allow named services and ports in the lab; remove obsolete openings.

For each ``ZONES`` entry the deploy permits the ``http``/``https`` services and
the ``9100/tcp`` and ``5000-5010/udp`` ports with ``firewalld.zone_service``
and ``firewalld.port``, then retires the obsolete ``ftp`` service and
``9000/tcp`` port via ``present=False``. All are ``sudo``/``when=is_ubuntu``
and require both zones before the shared installer converges them.

Run it with::

    uv run python examples/articles/firewalld/firewalld_rules.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import ZONES, execute, is_ubuntu, load_inventory, parser
from firewalld_install import provision


def deploy(host):
    for zone in ZONES:
        for service in ("http", "https"):
            yield op(firewalld.zone_service, name=f"Allow {service} in {zone}",
                     zone=zone, service=service, sudo=True, when=is_ubuntu)
        for port in ("9100/tcp", "5000-5010/udp"):
            yield op(firewalld.port, name=f"Allow {port} in {zone}", zone=zone,
                     port=port, sudo=True, when=is_ubuntu)
        yield op(firewalld.zone_service, name=f"Retire FTP in {zone}", zone=zone,
                 service="ftp", present=False, sudo=True, when=is_ubuntu)
        yield op(firewalld.port, name=f"Retire 9000/tcp in {zone}", zone=zone,
                 port="9000/tcp", present=False, sudo=True, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy,
                         apply_changes=args.apply, provision=provision, required_zones=ZONES)


if __name__ == "__main__":
    asyncio.run(main())
