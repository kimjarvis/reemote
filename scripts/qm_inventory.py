# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read a Proxmox cluster's guest inventory, changing nothing on the node.

This is the read-only companion to ``scripts/initilize_templates.py`` and
``scripts/reinitilize_hosts.py``, which build and rebuild guests. Nothing here
is an operation: the program gathers three facts, prints them and exits, so it
is safe to run against a node somebody else is using.

The three facts answer the questions a ``qm`` operator asks before changing
anything.

``QemuVms`` is the cluster's whole guest list: one record per VMID carrying the
node that runs the guest, the coarse ``running``/``stopped`` status, the
allocated memory (the listing's ``maxmem``) and the boot disk (``maxdisk``).
It comes from ``pvesh get /cluster/resources --type vm`` rather than ``qm
list``, which answers for the local node alone -- so on a cluster whose guests
all live elsewhere the ``qm list`` reading would be an empty one.

``QemuLocalNode`` is the node this host is: ``pvesh get /cluster/status`` marks
the node whose ``pveshd`` answered with ``local: 1``, and that name is what a
record's ``node`` has to match for a ``qm status``/``qm config`` run here to
reach the guest. A standalone node answers with its own single, local entry, so
the rule holds with no cluster at all.

``QemuNextVmId`` is the only allocation ``qm`` cannot answer locally, so it also
comes from ``pvesh`` (``get /cluster/nextid``). It is a *prediction*, not a
reservation: the template and fleet scripts pin their VMIDs instead, because a
guest a script could not name twice could never be rebuilt.

The two halves of the inventory are what the other scripts gate on. A VMID the
cluster already holds is skipped by the template build, since ``qm create``
collides cluster-wide and ``pool`` can only be given at create time; a guest on
another node is refused by every operation, because each ``qm`` command acts on
the node it runs on. This program prints both, so the reason a build skipped or
refused something is visible before anything is sent.

The inventory is hard-coded: one host, the node itself, logged in as ``root``.
It is the same inventory the three operational scripts carry -- edit the
address, user and key path for your own node. ``qm`` and ``pvesh`` reach the
local PGD socket as the invoking user, and ``root`` is the login that owns the
``/var/run/qemu-server`` sockets, so nothing is elevated here; an unprivileged
login must set ``SUDO = True``.

Run it with::

    uv run python scripts/qm_inventory.py
    uv run python scripts/qm_inventory.py --json
"""

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    qm,
    validate_inventory,
)

#: The one host this script reads. The node runs Debian with Proxmox VE, which
#: is the apt family in this inventory schema; ``root`` is the only login that
#: owns the ``/var/run/qemu-server`` sockets ``qm`` talks to.
NODE: dict = {
    "host": "proxmox",
    "family": "Ubuntu",
    "connection": {
        "address": "192.168.0.20",
        "username": "root",
        "known_hosts": None,
        "key_path": "~/.ssh/id_ed25519",
    },
}

INVENTORY = [NODE]

# ``qm`` and ``pvesh`` need root on a PVE node, and the login above is root, so
# nothing is elevated. An unprivileged login must set ``SUDO = True``: the
# module's own documentation drives every fact and operation that way.
SUDO = False
SU = False
DOAS = False


@dataclass(frozen=True)
class Cluster:
    """The three cluster-wide facts, gathered once.

    Attributes:
        node: The local node's name, as ``pvesh get /cluster/status`` marks it.
        next_vmid: The VMID the cluster would hand out next.
        vms: Every QEMU guest in the cluster, keyed by VMID.
    """

    node: str
    next_vmid: int
    vms: dict[int, qm.QemuVm]

    @property
    def local(self) -> dict[int, qm.QemuVm]:
        """The guests a ``qm`` command on this host can reach."""
        return {
            vmid: vm for vmid, vm in self.vms.items() if vm["node"] == self.node
        }

    @property
    def remote(self) -> dict[int, qm.QemuVm]:
        """The guests the cluster lists and every operation here refuses."""
        return {
            vmid: vm for vmid, vm in self.vms.items() if vm["node"] != self.node
        }


async def collect(host: Host) -> Cluster:
    """Gather the three facts on one connection.

    ``gather_fact`` is the library's own fan-out -- one fact across many hosts,
    keyed by host name -- and with a single host it is the same read a driver
    memoizes. Every keyword is forwarded to the fact's ``process``, which is
    where the escalation spelling has to match. The caller owns the connection:
    nothing here opens or closes it.
    """
    vms = (
        await gather_fact([host], qm.QemuVms, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]
    node = (
        await gather_fact([host], qm.QemuLocalNode, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]
    next_vmid = (
        await gather_fact([host], qm.QemuNextVmId, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]
    return Cluster(node=node, next_vmid=next_vmid, vms=vms)


def as_document(cluster: Cluster) -> list[dict]:
    """Every guest as a JSON-ready row, in VMID order."""
    return [
        {
            "vmid": vmid,
            "node": vm["node"],
            "name": vm["name"],
            "status": vm["status"],
            "mem_mib": round(vm["mem_mib"], 1),
            "bootdisk_gib": round(vm["bootdisk_gib"], 2),
        }
        for vmid, vm in sorted(cluster.vms.items())
    ]


def render(cluster: Cluster) -> str:
    """The cluster as a table, framed by the local node and the next free VMID."""
    local, remote = len(cluster.local), len(cluster.remote)
    lines = [
        f"== node {cluster.node}: {local} local guest(s), {remote} on another node =="
    ]
    if not cluster.vms:
        lines.append("  the cluster holds no guests")
    for vmid, vm in sorted(cluster.vms.items()):
        lines.append(
            f"  {vmid:>6} {vm['name']:<24} {vm['status']:<10}"
            f"  {vm['node']:<12}"
            f"  mem={vm['mem_mib']:>7.1f}MiB"
            f"  bootdisk={vm['bootdisk_gib']:>6.2f}GiB"
        )
    if cluster.vms:
        memory = sum(vm["mem_mib"] for vm in cluster.vms.values())
        disk = sum(vm["bootdisk_gib"] for vm in cluster.vms.values())
        lines.append(f"  total: {memory:.1f}MiB memory, {disk:.2f}GiB boot disk")
    lines.append(f"  next free VMID: {cluster.next_vmid}")
    return "\n".join(lines)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="Read the Proxmox cluster inventory.")
    cli.add_argument(
        "--json", action="store_true", help="print the guest rows as JSON"
    )
    return cli


async def main() -> None:
    args = parser().parse_args()
    try:
        validate_inventory(INVENTORY)
        host = Host.from_inventory(NODE)
        try:
            cluster = await collect(host)
        finally:
            await host.aclose()
    except (OSError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        # The node is unreachable, ``qm`` or ``pvesh`` refused a command, or the
        # tool answered something no fact could parse. Print the typed message
        # rather than a traceback: this is a read, so nothing is half-done.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.json:
        print(json.dumps(as_document(cluster), indent=2))
    else:
        print(render(cluster))


if __name__ == "__main__":
    asyncio.run(main())
