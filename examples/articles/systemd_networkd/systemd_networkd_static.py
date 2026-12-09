# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write one static-IPv4 ``.network`` unit with ``systemd_networkd.network_unit``.

The example manages ``/etc/systemd/network/60-reemote-eth1.network``: a whole
INI document handed to the operation as a plain string. ``network_unit`` reads
the file back through ``NetworkdUnitFile`` and compares **byte for byte** — the
trailing newline is part of the contract — so a template file, a handler and a
"restart if changed" notification all collapse into one request: the reload is
*chained by the operation itself*, and only on a real change.

The unit gives an interface a static address, a gateway, two resolvers and a
search domain — the same content a Jinja ``10-eth0.network.j2`` template would
render::

    [Match]
    Name=eth1

    [Network]
    Address=10.30.0.11/24
    Gateway=10.30.0.1
    DNS=1.1.1.1
    DNS=9.9.9.9
    Domains=lab.example

**Nothing here touches the interface carrying the session.** The ``[Match]``
names ``eth1``, which the lab host does not have, so the chained ``networkctl
reload`` re-reads every unit file — including netplan's rendered copies under
``/run/systemd/network`` — and reconfigures no live link. Point a ``Name=`` at
a real interface only on a machine you can reach out of band: changing the
address or default route of the link carrying your SSH session drops it.

Run it with::

    uv run python examples/articles/systemd_networkd/systemd_networkd_static.py
    uv run python examples/articles/systemd_networkd/systemd_networkd_static.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, systemd_networkd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from systemd_networkd_article_common import (
    STATIC_UNIT,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

STATIC_CONTENT = (
    "# Managed by Reemote. Do not edit by hand.\n"
    "[Match]\n"
    "Name=eth1\n"
    "\n"
    "[Network]\n"
    "Address=10.30.0.11/24\n"
    "Gateway=10.30.0.1\n"
    "DNS=1.1.1.1\n"
    "DNS=9.9.9.9\n"
    "Domains=lab.example\n"
    "\n"
    "[Link]\n"
    "MTUBytes=9000\n"
)


def deploy(host):
    yield op(
        systemd_networkd.network_unit,
        name="Configure a static IPv4 address on eth1",
        filename=STATIC_UNIT,
        content=STATIC_CONTENT,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
