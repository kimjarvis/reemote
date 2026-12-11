# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Rebuild the demo guests on the Proxmox node with the ``qm`` module.

The script retires the previous roster (VMIDs 100-106) and rebuilds one guest
per template (1001-1007): a full clone, re-pointed at the MAC the router binds
to its address, grown to 32G, then started. It is the reemote spelling of the
shell recipe that does the same with ``qm stop``/``qm destroy --purge``/
``qm clone``/``qm set``/``qm resize``/``qm start``.

The inventory is hard-coded: one host, the node itself, logged in as ``root``.
It is not read from ``inventory.json`` -- the node is the tool this script
drives, and the seven guests the script creates are what that file describes.
``--write-inventory PATH`` emits that roster, derived from the table below, so
the two cannot drift. It needs no connection and does nothing else. Only the
seven derived entries are written -- ``inventory.json`` also carries keys no
guest implies (``tags``, ``crowdsec_role``, ``wg_address``) -- so the output is
for comparison, not a wholesale replacement for that file.

Each guest's VMID is its address's last octet (``alma10`` at 192.168.0.111 is
VMID 111), derived from the same MAC the DHCP table binds. That is a deliberate
departure from the recipe's ``export VM_ID=$(pvesh get /cluster/nextid)``: the
next free VMID is a fact, read before the deploy is applied, so seven clones in
one deploy would all be handed ``107`` and the second ``qm clone`` would fail --
and even run one clone per deploy, ``nextid`` hands out a *new* number every
time, so the script could never report "nothing to do". A pinned VMID is what
makes a second run converge: the clone sees its target, the config and disk see
no drift, and the guest is already up.

The work spans three runs rather than one deploy, because ``run()`` materializes
every request against the facts as they were *before* it: a clone, a config
change or a start issued in the same deploy as the destroy that precedes them
would each read a guest that is not there yet, and raise. A ``dry=True`` preview
is planning, which reports those as plan lines instead, so the default run shows
the entire intent as one flow before anything is sent.

The guest name is likewise set by ``qm.config`` rather than by the clone's
``vm_name``: ``qm clone`` refuses a name another guest on the node already
holds, and before the retire phase runs that name is still on VMID 100.

The images in the table are provenance -- the cloud images the templates were
imported from. This script imports nothing; it clones what is already there.

Nothing is sent unless ``--apply`` is given. After a real run the guests boot
with ``ip=dhcp`` through cloud-init, so they answer SSH a few seconds after
``qm start`` returns. Run it with::

    uv run python scripts/reinitilize_hosts.py
    uv run python scripts/reinitilize_hosts.py --apply
    uv run python scripts/reinitilize_hosts.py --write-inventory /tmp/guests.json
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    op,
    qm,
    run,
    validate_inventory,
)

#: The one host this script drives. The node runs Debian with Proxmox VE, which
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

# The VMIDs the roster held before this rebuild, in the order the recipe lists
# them. Destroying an absent guest is a no-op, so the list is kept verbatim
# rather than derived: it is what has to go, not what happens to be there.
RETIRED_VMIDS = (100, 101, 102, 103, 104, 105, 106)

NETWORK = "192.168.0"
KEY_PATH = "~/.ssh/id_ed25519"
BRIDGE = "vmbr0"
DRIVE = "scsi0"
DISK_SIZE = "32G"

# The login each family's cloud image creates: ``supervisor`` for the RedHat and
# Ubuntu images, whose cloud-init sets it, and ``alpine`` for the Alpine ones.
USERS = {"RedHat": "supervisor", "Ubuntu": "supervisor", "Alpine": "alpine"}


@dataclass(frozen=True)
class Guest:
    """One demo guest: its template, and how it is addressed once built.

    Attributes:
        template: The VMID of the pre-existing template to clone.
        name: The guest name, which is also the inventory host name.
        mac: The static address the router's DHCP table binds to it.
        image: The cloud image the template was imported from.
        family: The inventory ``family`` of the resulting host.
    """

    template: int
    name: str
    mac: str
    image: str
    family: str


# ``BC:24:11`` is the range this node hands its guests, and the trailing
# ``00:01:NN`` is the address's last octet written as digits, so the MAC below
# is what makes ``alma10`` 192.168.0.111. The templates on the node answer to
# ``alma10-Template`` and its kin, each with the template's own MAC on ``net0``
# -- which is the reason every clone is re-pointed rather than inherited.
GUESTS: tuple[Guest, ...] = (
    Guest(
        1001,
        "alma10",
        "BC:24:11:00:01:11",
        "AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2",
        "RedHat",
    ),
    Guest(
        1002,
        "centos9",
        "BC:24:11:00:01:12",
        "CentOS-Stream-GenericCloud-9-latest.x86_64.qcow2",
        "RedHat",
    ),
    Guest(
        1003,
        "ubuntu26",
        "BC:24:11:00:01:13",
        "ubuntu-26.04-server-cloudimg-amd64.img",
        "Ubuntu",
    ),
    Guest(
        1004,
        "ubuntu24",
        "BC:24:11:00:01:14",
        "noble-server-cloudimg-amd64.img",
        "Ubuntu",
    ),
    Guest(
        1005,
        "ubuntu22",
        "BC:24:11:00:01:15",
        "jammy-server-cloudimg-amd64.img",
        "Ubuntu",
    ),
    Guest(
        1006,
        "alpine325",
        "BC:24:11:00:01:16",
        "alpine-3.25.0-x86_64-cloudinit-r0.qcow2",
        "Alpine",
    ),
    Guest(
        1007,
        "alpine322",
        "BC:24:11:00:01:17",
        "alpine-3.22.8-x86_64-bios-cloudinit-r0.qcow2",
        "Alpine",
    ),
)


def octet(mac: str) -> int:
    """The last octet of the IPv4 address a ``BC:24:11`` guest MAC is bound to."""
    return int("".join(mac.split(":")[-2:]))


def vmid_of(guest: Guest) -> int:
    """The guest's VMID: the same number as the last octet of its address."""
    return octet(guest.mac)


def guest_inventory() -> list[dict]:
    """The ``inventory.json`` roster this table implies, validated on the way out.

    Everything a host entry needs comes from the guest it describes -- the name
    and family directly, the address from its MAC, the login user from the
    family -- so the file and the VMs cannot disagree.
    """
    inventory = [
        {
            "host": guest.name,
            "family": guest.family,
            "connection": {
                "address": f"{NETWORK}.{octet(guest.mac)}",
                "username": USERS[guest.family],
                "known_hosts": None,
                "key_path": KEY_PATH,
            },
        }
        for guest in GUESTS
    ]
    validate_inventory(inventory)
    return inventory


def retire_vms(host: Host) -> Generator[OperationRequest]:
    """Destroy the previous roster, stopping each guest that is still up.

    ``present=False`` is ``qm destroy --purge``, and the operation yields the
    ``qm stop`` it needs first because ``qm destroy`` refuses a running guest.
    A VMID that is already gone reports no change, which is what lets the script
    be run twice.
    """
    for vmid in RETIRED_VMIDS:
        yield op(
            qm.vm,
            name=f"Retire VM {vmid}",
            vmid=vmid,
            present=False,
            purge=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def clone_templates(host: Host) -> Generator[OperationRequest]:
    """Clone each template to the VMID its address implies.

    The name stays out of the clone on purpose: ``qm.clone`` refuses a name
    another guest on the node holds, and the facts this phase reads were taken
    before the retire phase ran. ``configure_guests`` names each clone once the
    old guest is gone, from the same table.
    """
    for guest in GUESTS:
        yield op(
            qm.clone,
            name=f"Clone VM {guest.template} as {guest.name}",
            vmid=vmid_of(guest),
            template=guest.template,
            full=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def configure_guests(host: Host) -> Generator[OperationRequest]:
    """Name each clone, bind its MAC, grow its disk, and bring it up.

    Three loops rather than one guest at a time, because a phase applies its
    requests in order: every guest is configured and resized while it is still
    stopped, and only then started, which is the order the recipe uses and the
    one ``qm set`` is happiest with. ``net0`` is spelled exactly as ``qm config``
    prints it, so the second run of this script finds no drift.
    """
    for guest in GUESTS:
        yield op(
            qm.config,
            name=f"Name and wire {guest.name}",
            vmid=vmid_of(guest),
            options=(
                f"name={guest.name}",
                f"net0=virtio={guest.mac},bridge={BRIDGE}",
            ),
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )
    for guest in GUESTS:
        yield op(
            qm.disk,
            name=f"Grow {guest.name} to {DISK_SIZE}",
            vmid=vmid_of(guest),
            drive=DRIVE,
            size=DISK_SIZE,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )
    for guest in GUESTS:
        yield op(
            qm.state,
            name=f"Start {guest.name}",
            vmid=vmid_of(guest),
            running=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


PHASES: tuple[tuple[str, Callable[[Host], Generator[OperationRequest]]], ...] = (
    ("Retiring VMs 100-106", retire_vms),
    ("Cloning the templates", clone_templates),
    ("Configuring and starting the guests", configure_guests),
)


def reinitialize(host: Host) -> Generator[OperationRequest]:
    """Every phase as one deploy -- the shape a preview shows.

    The apply does not run this: it runs each phase in its own ``run()``, so a
    phase reads facts its predecessor already changed. A preview sends nothing,
    so the whole flow can be planned at once, and the requests that need a guest
    an earlier request creates report a plan line saying so.
    """
    for _, phase in PHASES:
        yield from phase(host)


async def show_guests(label: str) -> None:
    """Print the node's ``qm list``, outside any deploy, as read-only context."""
    host = Host.from_inventory(NODE)
    try:
        gathered = await gather_fact(
            [host], qm.QemuVms, sudo=SUDO, su=SU, doas=DOAS
        )
    finally:
        await host.aclose()
    vms = gathered[host.name]
    print(f"== {label}: qm list ==")
    if not vms:
        print("  the node holds no guests")
        return
    for vmid in sorted(vms):
        entry = vms[vmid]
        pid = f" pid={entry['pid']}" if entry["pid"] else ""
        print(
            f"  {vmid:>6} {entry['name']:<20} {entry['status']:<10}"
            f"  mem={entry['mem_mib']:>7.1f}MiB"
            f"  bootdisk={entry['bootdisk_gib']:>6.2f}GiB{pid}"
        )


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="Rebuild the demo guests on the node.")
    cli.add_argument("--apply", action="store_true", help="change the node")
    cli.add_argument(
        "--write-inventory",
        type=Path,
        metavar="PATH",
        help="write the guest roster this table implies to PATH and exit",
    )
    return cli


async def main() -> None:
    args = parser().parse_args()
    try:
        if args.write_inventory is not None:
            roster = guest_inventory()
            args.write_inventory.write_text(
                json.dumps(roster, indent=2) + "\n", encoding="utf-8"
            )
            print(f"Wrote {len(roster)} hosts to {args.write_inventory}")
            return

        await show_guests("Before")

        if not args.apply:
            plans, _, _ = await run(INVENTORY, reinitialize, dry=True)
            print("\n== Preview (dry=True; nothing is sent) ==")
            print(format_plan(plans))
            print(
                "\nPreview only; pass --apply to retire the old guests and "
                "rebuild them."
            )
            return

        for title, phase in PHASES:
            print(f"\n== {title} ==")
            _, report, _ = await run(INVENTORY, phase)
            assert report is not None
            print(format_log(report))

        await show_guests("After")
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The node is unreachable, ``qm`` or ``pvesh`` refused a command, or
        # root was not available for it. Print the typed message rather than a
        # traceback: a half-rebuilt roster is exactly when the operator needs to
        # read what stopped the run.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
