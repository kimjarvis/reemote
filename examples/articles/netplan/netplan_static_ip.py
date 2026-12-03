# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write one static-IPv4 netplan drop-in with ``netplan.config``.

The example manages ``/etc/netplan/60-reemote-static.yaml``: a complete YAML
document, written verbatim, that gives a lab interface a static address, a
default route and two resolvers. The ``60`` prefix sorts after the vendor's
``50-cloud-init.yaml``, so this file merges last and wins for the device it
declares.

``netplan.config`` compares the desired text against what ``NetplanFile`` reads
back and yields nothing when they match. A changed write is a spool transfer plus
an elevated install, followed by ``netplan generate`` because ``validate``
defaults to ``True``: the generator parses every drop-in and renders ``/run``
state, so a malformed document fails the deploy here instead of reaching the
running stack.

**Nothing in this example touches the live network.** Writing a drop-in changes
what the host *would* configure; ``netplan apply`` changes what it *does*. The
addressed device is ``eth1``, which the lab host does not have, and it is marked
``optional: true`` so a missing device never blocks boot. Point ``eth1`` at a
real interface only on a machine you can reach out of band, and use the rollback
window shown by ``netplan_apply_try.py``.

Run it with::

    uv run python examples/articles/netplan/netplan_static_ip.py
    uv run python examples/articles/netplan/netplan_static_ip.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import netplan, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from netplan_article_common import (
    STATIC_DROPIN,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)

STATIC_CONTENT = """\
# Managed by Reemote. Do not edit by hand.
network:
  version: 2
  renderer: networkd
  ethernets:
    eth1:
      dhcp4: false
      dhcp6: false
      optional: true
      addresses:
        - 10.30.0.11/24
      routes:
        - to: default
          via: 10.30.0.1
      nameservers:
        search:
          - lab.example
        addresses:
          - 1.1.1.1
          - 9.9.9.9
"""


def deploy(host):
    yield op(
        netplan.config,
        name="Configure a static IPv4 address on eth1",
        path=STATIC_DROPIN,
        content=STATIC_CONTENT,
        sudo=True,
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
