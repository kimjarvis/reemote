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
drives, and the guests the script creates are what that file describes. Every run
prints that roster to the console as indented JSON, derived from the table below
so the two cannot drift, and ``--print-inventory`` prints *only* that document --
no connection and no other output -- so it can be redirected::

    uv run python scripts/reinitilize_hosts.py --print-inventory

Only the derived guest entries are ever emitted, not the node's own entry, and
``inventory.json`` also carries keys no guest implies (``tags``,
``crowdsec_role``, ``wg_address``) -- so redirecting the output over that file
would drop them.

Each guest's VMID is its address's last octet (``alma10`` at 192.168.0.111 is
VMID 111), derived from the same MAC the DHCP table binds. That is a deliberate
departure from the recipe's ``export VM_ID=$(pvesh get /cluster/nextid)``: the
next free VMID is a fact, read before the deploy is applied, so seven clones in
one deploy would all be handed ``107`` and the second ``qm clone`` would fail --
and even run one clone per deploy, ``nextid`` hands out a *new* number every
time, so the script could never report "nothing to do". A pinned VMID is what
makes a second run converge: the clone sees its target, the config and disk see
no drift, and the guest is already up.

The work spans one run per phase rather than one deploy, because ``run()``
materializes every request against the facts as they were *before* it: a clone, a
config change or a start issued in the same deploy as the destroy that precedes
them would each read a guest that is not there yet, and raise. A ``dry=True``
preview is planning, which reports those as plan lines instead, so the default
run shows the entire intent as one flow before anything is sent. The same is why
``--reseed`` stops the guests in a phase of its own ahead of the start -- inside
one deploy the start would still read the running status the stop was planned
against, and report nothing to do.

The guest name is likewise set by ``qm.config`` rather than by the clone's
``vm_name``: ``qm clone`` refuses a name another guest on the node already
holds, and before the retire phase runs that name is still on VMID 100.

The images in the table are provenance -- the cloud images the templates were
imported from. This script imports nothing; it clones what is already there.

Every template also carries ``searchdomain: example.com``, and PVE folds that
into the cloud-init user-data it generates: ``hostname: alma10`` plus
``fqdn: alma10.example.com``. What the guest then writes to ``/etc/hostname``
depends on the cloud-init in the image, which is why the fleet was inconsistent:
the EL guests shipped cloud-init 24.4, which prefers the FQDN, so ``alma10``
answered as ``alma10.example.com``, while Ubuntu 26.04's cloud-init 26.2 and the
Alpine image's 26.2.1 prefer the short name. The configuration phase therefore
deletes ``searchdomain`` besides setting ``name``: with no search domain PVE emits
``fqdn: alma10``, and every cloud-init writes the plain name, so an in-guest
``uname -n`` matches the inventory alias on all three families. PVE rebuilds that
ISO on ``qm start`` whenever the config is newer than the attached one: ``qm set``
by itself leaves it alone, and ``qm reboot`` never detaches it. A clone this script
has just configured therefore reseeds itself, but a guest that already existed
needs a cold cycle: ``--reseed`` stops and then starts the selected guests, which
is the recipe's own ``qm stop``/``qm start`` pair. It is a request rather than a
reconciliation: it cycles every named guest whether or not the seed has drifted,
so pass it only when the seed is known stale. The two Alpine guests needed no
cycle -- they already answered as ``alpine325``, and clearing the key on them only
brings their user-data into line with the rest of the fleet. What a delete on a
*running* guest does leave behind is worth knowing: PVE copies the old value into
a ``[special:cloudinit]`` section of the conf, which ``qm config`` does not print,
so the config phase sees no drift and converges -- only the next cold start clears
the section.

``--guest NAME`` (repeatable) narrows the run to the named guests: their old
VMIDs are the only ones retired, and the guests that are not named are not
touched at all -- which is how a rebuild is redone for the two that came up with
the wrong hostname. Nothing is sent unless ``--apply`` is given. After a real run
the guests boot with ``ip=dhcp`` through cloud-init, so they answer SSH a few
seconds after ``qm start`` returns. Run it with::

    uv run python scripts/reinitilize_hosts.py
    uv run python scripts/reinitilize_hosts.py --apply
    uv run python scripts/reinitilize_hosts.py --print-inventory

To reseed two guests the node already has::

    uv run python scripts/reinitilize_hosts.py --apply --reseed \
        --guest alma10 --guest centos9

Because the clone phase short-circuits on a VMID the node already holds, a plain
``--apply`` on a roster that is already built (the live guests now sit at VMIDs
111-117, while the retire phase still names the old 100-106) plans zero changes and
rebuilds nothing. ``--reset`` turns the run into a genuine whole-fleet rebuild: the
retire phase destroys each guest's current VMID (``qm destroy --purge``, which frees
the name too) so the clone phase re-clones it fresh from its template. It is
destructive -- every in-guest change on the selected guests is erased -- so it is
opt-in, and it only takes effect together with ``--apply``::

    uv run python scripts/reinitilize_hosts.py --apply --reset
"""

import argparse
import asyncio
import functools
import json
import sys
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass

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
# them -- positionally parallel to ``GUESTS``, which is what ``old_vmid`` reads.
# Destroying an absent guest is a no-op, so the list is kept verbatim rather than
# derived: it is what has to go, not what happens to be there.
RETIRED_VMIDS = (100, 101, 102, 103, 104, 105, 106)

NETWORK = "192.168.0"
KEY_PATH = "~/.ssh/id_ed25519"
BRIDGE = "vmbr0"
DRIVE = "scsi0"
DISK_SIZE = "32G"

# Dropped from every guest so cloud-init is handed a hostname with no domain
# attached to it; see the ``searchdomain`` discussion at the top of this file.
DROP_KEYS = ("searchdomain",)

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


def old_vmid(guest: Guest) -> int:
    """The VMID ``guest`` held before this rebuild, from the parallel table."""
    return RETIRED_VMIDS[GUESTS.index(guest)]


def selected_guests(names: list[str] | None) -> tuple[Guest, ...]:
    """The guests this run touches -- the whole roster unless names are given.

    ``argparse`` has already rejected an unknown name against ``choices``, so
    every name here maps to exactly one entry of the table.
    """
    if not names:
        return GUESTS
    by_name = {guest.name: guest for guest in GUESTS}
    return tuple(by_name[name] for name in names)


def _join(values: Iterable[int]) -> str:
    """VMIDs as a phase title can carry them: ``100, 101``."""
    return ", ".join(str(value) for value in values)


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


def retire_vms(
    host: Host, *, guests: tuple[Guest, ...], reset: bool = False
) -> Generator[OperationRequest]:
    """Destroy the previous roster, stopping each guest that is still up.

    ``present=False`` is ``qm destroy --purge``, and the operation yields the
    ``qm stop`` it needs first because ``qm destroy`` refuses a running guest.
    A VMID that is already gone reports no change, which is what lets the script
    be run twice, and which is why a narrowed run retires only the old numbers of
    the guests it names.

    With ``reset`` the phase also destroys each guest's *current* VMID before the
    clone phase runs, which is the only way to force a real rebuild: the clone
    short-circuits on a VMID the node already holds, so retiring 111-117 here frees
    them for a fresh clone in the next phase. That is the whole point of ``--reset``,
    and it is destructive to every in-guest change on those guests.
    """
    for guest in guests:
        vmid = old_vmid(guest)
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
        if reset:
            live = vmid_of(guest)
            if live != vmid:
                yield op(
                    qm.vm,
                    name=f"Rebuild -- destroy live VM {live}",
                    vmid=live,
                    present=False,
                    purge=True,
                    sudo=SUDO,
                    su=SU,
                    doas=DOAS,
                )


def clone_templates(
    host: Host, *, guests: tuple[Guest, ...]
) -> Generator[OperationRequest]:
    """Clone each template to the VMID its address implies.

    The name stays out of the clone on purpose: ``qm.clone`` refuses a name
    another guest on the node holds, and the facts this phase reads were taken
    before the retire phase ran. ``configure_guests`` names each clone once the
    old guest is gone, from the same table. A VMID the node has already built
    reports no change rather than re-cloning over it.
    """
    for guest in guests:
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


def configure_guests(
    host: Host, *, guests: tuple[Guest, ...]
) -> Generator[OperationRequest]:
    """Name each clone, bind its MAC, drop its search domain, grow its disk.

    Two loops rather than one guest at a time, because a phase applies its
    requests in order: every guest is configured and resized while it is still
    stopped, and ``start_guests`` brings them up afterwards, which is the order
    the recipe uses and the one ``qm set`` is happiest with. ``net0`` is spelled
    exactly as ``qm config`` prints it, so the second run of this script finds no
    drift -- and ``searchdomain`` is deleted in the same command, since it is what
    turns the guest's cloud-init hostname into an FQDN.
    """
    for guest in guests:
        yield op(
            qm.config,
            name=f"Name and wire {guest.name}",
            vmid=vmid_of(guest),
            options=(
                f"name={guest.name}",
                f"net0=virtio={guest.mac},bridge={BRIDGE}",
            ),
            delete_keys=DROP_KEYS,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )
    for guest in guests:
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


def cut_power(host: Host, *, guests: tuple[Guest, ...]) -> Generator[OperationRequest]:
    """Stop the selected guests so their next start rebuilds the cloud-init seed.

    ``force=True`` is ``qm stop`` rather than ``qm shutdown``: the shutdown needs
    the guest to answer, and this node has ``guest-exec`` disabled, so the forced
    stop is both the reliable one and the one the recipe uses.
    """
    for guest in guests:
        yield op(
            qm.state,
            name=f"Stop {guest.name} to reseed it",
            vmid=vmid_of(guest),
            running=False,
            force=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def start_guests(
    host: Host, *, guests: tuple[Guest, ...]
) -> Generator[OperationRequest]:
    """Bring the guests up.

    ``qm start`` is where PVE writes a cloud-init config back out to the attached
    seed drive when the two have drifted apart, so this is the phase that actually
    reseeds a guest.
    """
    for guest in guests:
        yield op(
            qm.state,
            name=f"Start {guest.name}",
            vmid=vmid_of(guest),
            running=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


#: What ``run()`` wants from a phase: a callable taking the host.
Phase = Callable[[Host], Generator[OperationRequest]]


def phases(
    guests: tuple[Guest, ...], reseed: bool, reset: bool = False
) -> tuple[tuple[str, Phase], ...]:
    """The run as ordered phases, each applied in its own ``run()``.

    Every phase is bound to ``guests``, so ``--guest`` narrows all of them at
    once. The start is always last; ``--reseed`` puts a stop phase ahead of it,
    which is the only way the cold cycle survives the pre-deploy facts a single
    deploy would read. ``--reset`` widens the retire phase to each guest's current
    VMID, freeing it so the clone phase re-clones from template instead of skipping.
    """
    retire_label = f"Retiring VMs {_join(old_vmid(guest) for guest in guests)}"
    if reset:
        retire_label += f" and live VMs {_join(vmid_of(guest) for guest in guests)}"
    built: list[tuple[str, Phase]] = [
        (
            retire_label,
            functools.partial(retire_vms, guests=guests, reset=reset),
        ),
        ("Cloning the templates", _bound(clone_templates, guests)),
        ("Configuring the guests", _bound(configure_guests, guests)),
    ]
    if reseed:
        built.append(
            ("Stopping the guests to reseed cloud-init", _bound(cut_power, guests))
        )
    built.append(("Starting the guests", _bound(start_guests, guests)))
    return tuple(built)


def _bound(
    phase: Callable[..., Generator[OperationRequest]], guests: tuple[Guest, ...]
) -> Phase:
    """Bind ``guests`` to a phase so it is a ``host``-only deploy function."""
    return functools.partial(phase, guests=guests)


def whole_flow(guests: tuple[Guest, ...], reseed: bool, reset: bool = False) -> Phase:
    """Every phase as one deploy -- the shape a preview shows.

    The apply does not run this: it runs each phase in its own ``run()``, so a
    phase reads facts its predecessor already changed. A preview sends nothing,
    so the whole flow can be planned at once, and the requests that need a guest
    an earlier request creates report a plan line saying so. The one thing a
    preview cannot show is what ``--reseed`` buys: planned against one snapshot
    of the node, the start that follows the stop reports the guest already
    running, so only the stop is listed.
    """

    def flow(host: Host) -> Generator[OperationRequest]:
        for _, phase in phases(guests, reseed, reset):
            yield from phase(host)

    return flow


def show_roster(guests: tuple[Guest, ...]) -> None:
    """Print the guest entries as ``inventory.json`` would hold them.

    The whole roster every time -- that is the document the file is reconciled
    against -- followed by the guests this particular run touches.
    """
    print("== Guest inventory ==")
    print(json.dumps(guest_inventory(), indent=2))
    print(f"\nGuests this run touches: {', '.join(guest.name for guest in guests)}")


async def show_guests(label: str) -> None:
    """Print the node's ``qm list``, outside any deploy, as read-only context."""
    host = Host.from_inventory(NODE)
    try:
        gathered = await gather_fact([host], qm.QemuVms, sudo=SUDO, su=SU, doas=DOAS)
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
        "--reseed",
        action="store_true",
        help="stop then start the guests so cloud-init rebuilds their seed",
    )
    cli.add_argument(
        "--reset",
        action="store_true",
        help="DESTRUCTIVE: destroy each guest's current VMID before re-cloning it "
        "from its template, forcing a genuine rebuild (only with --apply)",
    )
    cli.add_argument(
        "--guest",
        dest="guests",
        action="append",
        choices=[guest.name for guest in GUESTS],
        metavar="NAME",
        help="touch only this guest (repeatable; default: every guest)",
    )
    cli.add_argument(
        "--print-inventory",
        action="store_true",
        help="print the guest roster this table implies as JSON and exit",
    )
    return cli


async def main() -> None:
    args = parser().parse_args()
    guests = selected_guests(args.guests)
    try:
        if args.print_inventory:
            print(json.dumps(guest_inventory(), indent=2))
            return

        show_roster(guests)
        await show_guests("Before")

        if not args.apply:
            plans, _, _ = await run(
                INVENTORY, whole_flow(guests, args.reseed, args.reset), dry=True
            )
            print("\n== Preview (dry=True; nothing is sent) ==")
            print(format_plan(plans))
            print(
                "\nPreview only; pass --apply to retire the old guests and "
                "rebuild them."
            )
            return

        for title, phase in phases(guests, args.reseed, args.reset):
            print(f"\n== {title} ==")
            _, report, _ = await run(INVENTORY, phase)
            assert report is not None
            print(format_log(report))

        await show_guests("After")
    except (OSError, InventoryError) as exc:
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
