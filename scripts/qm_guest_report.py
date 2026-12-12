# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Report on named guests of a Proxmox node, changing nothing on it.

``scripts/qm_inventory.py`` reads the cluster as a whole. This is the per-guest
half: it answers what one VMID is, whether it is the guest you think it is, and
whether it is ready to be tested against -- again with facts only, so it is safe
to run on a node somebody else is using.

The four per-guest facts are deliberately separate reads, because they disagree
about what "no answer" means and the operations rely on that.

``QemuVmStatus`` is the single ``status: <qmpstatus>`` line of ``qm status``,
which is the finer runtime vocabulary the inventory's coarse column does not
carry: ``prelaunch``, ``paused``, ``suspended`` and ``stoprequest`` all still
mean a QEMU process exists. ``QemuVmConfig`` is ``qm config`` parsed into the
property strings exactly as printed -- sorted keys, no ``digest``, a drive's
``size=`` intact -- so it is the drive and the hardware as the node renders
them. ``QemuVmLock`` projects that same config's one ``lock`` key, which is how
Proxmox records a running backup, migration, snapshot or clone task; a guest
holding one refuses most work. ``QemuVmSnapshots`` is ``qm listsnapshot`` in
tree order with the pseudo ``current`` leaf dropped, so it lists exactly the
names ``qm snapshot``/``qm rollback`` accept.

All four answer for the *local* node only: ``qm status`` on a guest that lives
on another member prints nothing, which is indistinguishable from a guest that
does not exist. So the cluster inventory is read first, and a VMID the cluster
lists on another node is reported by the node that holds it and not read at all.
That is the same rule the module's operations apply when they refuse a remote
guest instead of guessing.

The guest roster defaults to the three dev guests ``dev_inventory.json``
describes -- 119 ``dev-alpine325``, 120 ``dev-ubuntu26`` and 121 ``dev-alma10``
-- the small one-guest-per-family fleet cloned from templates 1006, 1003 and
1001. ``--vmid`` picks other VMIDs instead. ``--check`` turns the report into a
gate: it exits nonzero unless every guest it was asked about is present in the
cluster, local to this node, running, unlocked and holding a ``scsi0`` drive --
which is what "the test fleet is up" means for the article's last example.

The inventory is hard-coded: one host, the node itself, logged in as ``root``.
It is the same inventory ``scripts/initilize_templates.py``,
``scripts/reinitilize_hosts.py`` and ``scripts/reinitilize_dev_hosts.py`` carry.
``qm`` and ``pvesh`` reach the local PGD socket as the invoking user, and
``root`` is the login that owns the ``/var/run/qemu-server`` sockets, so nothing
is elevated; an unprivileged login must set ``SUDO = True``.

Run it with::

    uv run python scripts/qm_guest_report.py
    uv run python scripts/qm_guest_report.py --check
    uv run python scripts/qm_guest_report.py --vmid 111 --vmid 112
"""

import argparse
import asyncio
import sys
from collections.abc import Iterable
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

#: The default roster: the three dev guests, one per OS family.
VMIDS = (119, 120, 121)

#: The boot drive the templates imported their cloud image onto, and the key
#: ``--check`` insists on -- an unattached drive is not a test target.
DRIVE = "scsi0"


@dataclass(frozen=True)
class GuestReport:
    """One guest, as the cluster inventory and four per-node facts describe it.

    Attributes:
        vmid: The VMID that was asked about.
        name: The guest name, from the cluster inventory or ``VM <vmid>``.
        node: The node that runs the guest, or ``None`` when it is absent.
        status: ``qm status``'s QMP status, or ``None`` when it was not read.
        lock: The lock the guest holds, if any.
        snapshots: The snapshot names, oldest first, or ``None`` when unread.
        config: ``qm config``'s keys, or ``None`` when it was not read.
    """

    vmid: int
    name: str
    node: str | None
    status: str | None = None
    lock: str | None = None
    snapshots: list[str] | None = None
    config: dict[str, str] | None = None

    @property
    def present(self) -> bool:
        """Whether the cluster inventory lists this VMID at all."""
        return self.node is not None

    @property
    def readable(self) -> bool:
        """Whether the per-node facts were read, which needs a local guest."""
        return self.status is not None

    @property
    def problems(self) -> tuple[str, ...]:
        """Why this guest is not a usable test target, in the order worth reading."""
        if self.node is None:
            return (f"VM {self.vmid} is not in the cluster inventory",)
        if self.status is None:
            reason = (
                f"VM {self.vmid} lives on node {self.node}, which this host "
                "cannot read"
            )
            return (reason,)
        found: list[str] = []
        if self.status != "running":
            found.append(f"status is {self.status} rather than running")
        if self.lock:
            found.append(f"holds the {self.lock} lock")
        if self.config is not None and DRIVE not in self.config:
            found.append(f"has no {DRIVE} drive")
        return tuple(found)

    def render(self) -> str:
        """This guest as an indented block: what it is, and what it is made of."""
        lines = [f"== VM {self.vmid} ({self.name}) =="]
        if not self.present:
            lines.append("  not in the cluster inventory")
            return "\n".join(lines)
        if not self.readable:
            lines.append(f"  listed on node {self.node}, which this host cannot read")
            return "\n".join(lines)
        config = self.config or {}
        lock = f"  lock: {self.lock}" if self.lock else ""
        lines.append(f"  node:      {self.node}")
        lines.append(f"  status:    {self.status}{lock}")
        lines.append(
            f"  cpu:       {config.get('cores', 'unset')} core(s), "
            f"{config.get('memory', 'unset')}MiB"
        )
        lines.append(f"  {DRIVE}:     {config.get(DRIVE, 'unattached')}")
        lines.append(f"  net0:      {config.get('net0', 'unset')}")
        snapshots = ", ".join(self.snapshots or ()) or "none"
        lines.append(f"  snapshots: {snapshots}")
        return "\n".join(lines)


async def collect(
    host: Host, vmids: Iterable[int] = VMIDS
) -> tuple[GuestReport, ...]:
    """Read the cluster once, then the four per-node facts of every local guest.

    The cluster inventory is what tells a local guest from a remote one, and it
    is read with the same ``QemuLocalNode`` comparison the operations use. A
    remote guest is reported and not read: ``qm status`` would answer nothing for
    it, which is the answer an absent guest gives too.
    """
    local = (
        await gather_fact([host], qm.QemuLocalNode, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]
    inventory = (
        await gather_fact([host], qm.QemuVms, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]

    reports: list[GuestReport] = []
    for vmid in vmids:
        row = inventory.get(vmid)
        if row is None:
            reports.append(GuestReport(vmid=vmid, name=f"VM {vmid}", node=None))
            continue
        if row["node"] != local:
            reports.append(GuestReport(vmid=vmid, name=row["name"], node=row["node"]))
            continue
        status = (
            await gather_fact(
                [host], qm.QemuVmStatus, vmid, sudo=SUDO, su=SU, doas=DOAS
            )
        )[host.name]
        lock = (
            await gather_fact(
                [host], qm.QemuVmLock, vmid, sudo=SUDO, su=SU, doas=DOAS
            )
        )[host.name]
        snapshots = (
            await gather_fact(
                [host], qm.QemuVmSnapshots, vmid, sudo=SUDO, su=SU, doas=DOAS
            )
        )[host.name]
        config = (
            await gather_fact(
                [host], qm.QemuVmConfig, vmid, sudo=SUDO, su=SU, doas=DOAS
            )
        )[host.name]
        reports.append(
            GuestReport(
                vmid=vmid,
                name=row["name"],
                node=row["node"],
                status=status,
                lock=lock,
                snapshots=snapshots,
                config=config,
            )
        )
    return tuple(reports)


def render(reports: Iterable[GuestReport]) -> str:
    """Every report as one block per guest, separated by a blank line."""
    return "\n\n".join(report.render() for report in reports)


def check(reports: Iterable[GuestReport]) -> int:
    """Print every problem found and return 0 only when there was none."""
    checked = 0
    problems = 0
    for report in reports:
        checked += 1
        for problem in report.problems:
            problems += 1
            print(f"FAIL: {report.name} (VM {report.vmid}): {problem}")
    print(f"\n{checked} guest(s) checked, {problems} problem(s)")
    return 1 if problems else 0


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="Report on the guests of the node.")
    cli.add_argument(
        "--vmid",
        dest="vmids",
        action="append",
        type=int,
        metavar="N",
        help="report on this VMID (repeatable; default: the dev guests 119-121)",
    )
    cli.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero unless every guest is present, local, running and "
        "unlocked, with its scsi0 drive attached",
    )
    return cli


async def main() -> None:
    args = parser().parse_args()
    vmids = tuple(args.vmids) if args.vmids else VMIDS
    try:
        validate_inventory(INVENTORY)
        host = Host.from_inventory(NODE)
        try:
            reports = await collect(host, vmids)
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

    print(render(reports))
    if args.check:
        raise SystemExit(check(reports))


if __name__ == "__main__":
    asyncio.run(main())
