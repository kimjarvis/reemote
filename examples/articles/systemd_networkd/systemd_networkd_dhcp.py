# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Keep a link on DHCP with explicit lease behaviour, and stage a ``.link`` file.

Two unit kinds, one deploy:

* ``60-reemote-dhcp-eth2.network`` leaves the link on DHCP but pins down what
  the lease is allowed to do: ``UseDNS``/``UseNTP``/``UseRoutes`` name the
  lease options the daemon may apply, ``RouteMetric`` orders the default route
  against the other links, and ``SendHostname`` controls the option the
  server sees. ``IPv6AcceptRA=no`` mutes router discovery on a link that
  should answer only through its lease.
* ``90-reemote-lan99.link`` is a *device* file, and the teaching case: it
  shares ``/etc/systemd/network`` but belongs to **systemd-udevd**, not to
  networkd. It renames the device that appears on the given PCI path and sets
  its MAC and MTU before any ``.network`` can match the new name. Because
  ``networkctl reload`` does not re-read ``.link`` files, ``network_unit``
  never chains one for this kind — the write converges like any other, but
  udev applies it on the next event for that device (``udevadm test`` is how
  you inspect that, outside reemote).

Both names are absent on the lab host — no ``eth2``, nothing on that PCI
path — so the pair is inert until it matches a real device on a machine you
can reach out of band.

Run it with::

    uv run python examples/articles/systemd_networkd/systemd_networkd_dhcp.py
    uv run python examples/articles/systemd_networkd/systemd_networkd_dhcp.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, systemd_networkd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from systemd_networkd_article_common import (
    DHCP_UNITS,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

DHCP_CONTENT = (
    "# Managed by Reemote. Do not edit by hand.\n"
    "[Match]\n"
    "Name=eth2\n"
    "\n"
    "[Network]\n"
    "DHCP=yes\n"
    "IPv6AcceptRA=no\n"
    "\n"
    "[DHCPv4]\n"
    "UseDNS=yes\n"
    "UseNTP=yes\n"
    "UseRoutes=yes\n"
    "UseMTU=yes\n"
    "RouteMetric=100\n"
    "SendHostname=yes\n"
    "ClientIdentifier=mac\n"
)

LINK_CONTENT = (
    "# Managed by Reemote. Applied by systemd-udevd, not by networkctl reload.\n"
    "[Match]\n"
    "Path=pci-0000:00:03.0\n"
    "\n"
    "[Link]\n"
    "Name=lan99\n"
    "MACAddress=02:42:ac:11:00:99\n"
    "MTUBytes=9000\n"
    "AutoNegotiation=yes\n"
)


def deploy(host):
    yield op(
        systemd_networkd.network_unit,
        name=f"Write {DHCP_UNITS[0]}",
        filename=DHCP_UNITS[0],
        content=DHCP_CONTENT,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    # A .link write chains no reload: the daemon never reads these files, so
    # the operation deliberately yields only the write for this unit.
    yield op(
        systemd_networkd.network_unit,
        name=f"Write {DHCP_UNITS[1]}",
        filename=DHCP_UNITS[1],
        content=LINK_CONTENT,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
