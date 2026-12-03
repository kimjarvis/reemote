# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Keep two interfaces on DHCP while pinning which gateway and resolver win.

Static addressing is only half of a real host's network. This example manages a
pair of drop-ins that stay on DHCP but make the outcome predictable:

* ``match`` plus ``set-name`` renames whichever NIC carries the given address, so
  the configuration survives a rename of the kernel's prediction;
* ``dhcp4-overrides.route-metric`` orders the two default routes, so traffic
  leaves through the preferred link even though both offer a gateway;
* ``use-dns: false`` on the backup link stops its lease from replacing the
  resolvers the primary link installed;
* ``accept-ra: false`` and ``link-local: []`` mute IPv6 on a device that should be
  reachable only through its configured address;
* ``optional: true`` keeps a missing device from stalling the boot.

The group is written with ``validate=False`` on every request but the last,
because ``netplan generate`` parses *every* drop-in: one validation at the end of
a group costs the same as one per file and reports a broken sibling too. Both
devices are lab names the host does not have, so nothing here changes the running
network even after an apply.

Run it with::

    uv run python examples/articles/netplan/netplan_dhcp.py
    uv run python examples/articles/netplan/netplan_dhcp.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import netplan, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from netplan_article_common import (
    DHCP_DROPINS,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)

DHCP_LINKS = (
    (
        DHCP_DROPINS[0],
        """\
# Managed by Reemote. Primary DHCP link.
network:
  version: 2
  renderer: networkd
  ethernets:
    lab3:
      match:
        macaddress: "52:54:00:aa:bb:cc"
      set-name: lab3
      dhcp4: true
      dhcp6: false
      optional: true
      dhcp4-overrides:
        route-metric: 100
""",
    ),
    (
        DHCP_DROPINS[1],
        """\
# Managed by Reemote. Backup DHCP link.
network:
  version: 2
  renderer: networkd
  ethernets:
    lab4:
      dhcp4: true
      dhcp6: false
      optional: true
      accept-ra: false
      link-local: []
      dhcp4-overrides:
        route-metric: 200
        use-dns: false
""",
    ),
)


def deploy(host):
    last = len(DHCP_LINKS) - 1
    for index, (path, content) in enumerate(DHCP_LINKS):
        yield op(
            netplan.config,
            name=f"Configure DHCP on {path.rsplit('/', 1)[-1].removesuffix('.yaml')}",
            path=path,
            content=content,
            validate=index == last,
            sudo=True,
            when=is_ubuntu,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
