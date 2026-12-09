# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Layer a bond, a VLAN and a bridge with ``.netdev`` and ``.network`` units.

Virtual devices in systemd-networkd are declared in two places at once, and a
deployment that gets one half right silently does nothing:

* a ``.netdev`` file *creates* the device — ``[NetDev] Kind=bond`` (or
  ``vlan``, ``bridge``) plus the kind's own section (``[Bond]``, ``[VLAN]``,
  ``[Bridge]``);
* a ``.network`` file *enslaves and addresses* it — a member carries
  ``Bond=``/``Bridge=``/``VLAN=`` in ``[Network]``, and the device that should
  hold an address matches its own name.

The example lays the whole tree a layered infrastructure host uses, in one
deploy:

``eth3 + eth4 -> rmbond0 (802.3ad) -> rmvlan110 (VLAN 110) -> rmbr0``

The bond carries no address (the bridge is addressed instead), the VLAN is
listed on its parent's ``VLAN=`` and enslaved via ``Bridge=``, and the bridge
holds the management address plus one static route spelled as a ``[Route]``
section — the file-level counterpart of the free-form overrides a role's
config dictionary would need.

Every unit rides in a tuple of ``(filename, content)`` pairs; the loop writes
them all with ``reload=False`` but the last, so one chained ``networkctl
reload`` creates the netdevs and reconfigures the matching links at the end.
None of the member interfaces exists on the lab host, so the bond has no
slaves and the tree carries no traffic — but the three virtual links do come
up after the reload, which is exactly what removal takes back down.

Run it with::

    uv run python examples/articles/systemd_networkd/systemd_networkd_bond.py
    uv run python examples/articles/systemd_networkd/systemd_networkd_bond.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, systemd_networkd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from systemd_networkd_article_common import (
    BOND_UNITS,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

# (filename, content) in creation order: netdevs first, then the members,
# then each enslaved/addressed device. networkd reads every file regardless of
# order, but this is the order a reader follows.
BOND_TREE = (
    (
        BOND_UNITS[0],
        (
            "[NetDev]\nName=rmbond0\nKind=bond\n\n[Bond]\nMode=802.3ad\n"
            "TransmitHashPolicy=layer3+4\nLACPTransmitRate=fast\nMIIMonitorSec=1s\n"
        ),
    ),
    (
        BOND_UNITS[1],
        "[NetDev]\nName=rmvlan110\nKind=vlan\n\n[VLAN]\nId=110\n",
    ),
    (
        BOND_UNITS[2],
        (
            "[NetDev]\nName=rmbr0\nKind=bridge\n\n[Bridge]\nForwardDelay=15\n"
            "HelloTime=2\nMaxAge=20\n"
        ),
    ),
    (
        BOND_UNITS[3],
        (
            "[Match]\nName=eth3\n\n[Network]\nBond=rmbond0\n\n"
            "[Link]\nMTUBytes=9000\n"
        ),
    ),
    (
        BOND_UNITS[4],
        (
            "[Match]\nName=eth4\n\n[Network]\nBond=rmbond0\n\n"
            "[Link]\nMTUBytes=9000\n"
        ),
    ),
    (
        BOND_UNITS[5],
        (
            "[Match]\nName=rmbond0\n\n[Network]\nVLAN=rmvlan110\n\n"
            "[Link]\nMTUBytes=9000\n"
        ),
    ),
    (
        BOND_UNITS[6],
        (
            "[Match]\nName=rmvlan110\n\n[Network]\nBridge=rmbr0\n\n"
            "[Link]\nMTUBytes=9000\n"
        ),
    ),
    (
        BOND_UNITS[7],
        (
            "[Match]\nName=rmbr0\n\n[Network]\nAddress=172.30.110.10/24\n"
            "DNS=1.1.1.1\n\n[Route]\nDestination=10.100.0.0/16\n"
            "Gateway=172.30.110.1\n"
        ),
    ),
)


def deploy(host):
    last = len(BOND_TREE) - 1
    for index, (filename, content) in enumerate(BOND_TREE):
        yield op(
            systemd_networkd.network_unit,
            name=f"Write {filename}",
            filename=filename,
            content=content,
            reload=index == last,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
