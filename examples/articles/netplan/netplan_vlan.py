# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Layer VLANs and a bridge on a parent interface with one drop-in.

Netplan describes devices by their type, not by their order in the file: an
``ethernets:`` entry is a physical link, ``vlans:`` holds tagged subinterfaces
that name their parent through ``link`` and their tag through ``id``, and
``bridges:`` collects member devices. All three belong in one document, because a
VLAN that no file declares as a member of a bridge is simply a separate interface.

The example manages ``/etc/netplan/60-reemote-vlans.yaml``: an unaddressed parent
(``lab5``), two tagged children with their own subnets and a route on one of
them, and a bridge carrying the first VLAN. Every device is optional, so the
whole tree is inert on a host that has no ``lab5`` — which is exactly the state
this lab runs in. Reading it back is the point of ``netplan_inspect.py``: the
merged ``netplan get`` document shows the parent and its children together, no
matter which file contributed each of them.

Run it with::

    uv run python examples/articles/netplan/netplan_vlan.py
    uv run python examples/articles/netplan/netplan_vlan.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import netplan, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from netplan_article_common import (
    VLAN_DROPIN,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)

VLAN_CONTENT = """\
# Managed by Reemote. One parent, two VLANs, one bridge.
network:
  version: 2
  renderer: networkd
  ethernets:
    lab5:
      dhcp4: false
      dhcp6: false
      optional: true
  vlans:
    lab5.100:
      id: 100
      link: lab5
      addresses:
        - 10.100.0.10/24
    lab5.200:
      id: 200
      link: lab5
      addresses:
        - 10.200.0.10/24
      routes:
        - to: 10.201.0.0/24
          via: 10.200.0.1
  bridges:
    br-lab:
      optional: true
      interfaces:
        - lab5.100
      addresses:
        - 172.30.100.1/24
"""


def deploy(host):
    yield op(
        netplan.config,
        name="Ensure the VLAN and bridge layout",
        path=VLAN_DROPIN,
        content=VLAN_CONTENT,
        sudo=True,
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
