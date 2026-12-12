# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Rebuild the dev guests on the Proxmox node with the ``qm`` module.

The script destroys whatever the node holds at each guest's pinned VMID
(119-121) and rebuilds one guest per template: a full clone, re-pointed at the
MAC the router binds to its address, grown to 32G, then started. It is the
reemote spelling of the shell recipe that does the same with ``qm stop``/
``qm destroy --purge``/``qm clone``/``qm set``/``qm resize``/``qm start``.

The three guests are the small fleet ``dev_inventory.json`` describes: one guest
per OS family, ``dev-alpine325``, ``dev-ubuntu26`` and ``dev-alma10``. They
clone the very templates the demo fleet's three families span -- 1006, 1003 and
1001 -- so the table's template column is not in step with its VMID column: a
template is what a guest is copied from, and the demo fleet's own script
(``scripts/reinitilize_hosts.py``) clones the same three.

The inventory is hard-coded: one host, the node itself, logged in as ``root``.
It is not read from ``dev_inventory.json`` -- the node is the tool this script
drives, and the guests the script creates are what that file describes. Every
run prints that roster to the console as indented JSON, derived from the table
below so the two cannot drift, and ``--print-inventory`` prints *only* that
document -- no connection and no other output -- so it can be redirected::

    uv run python scripts/reinitilize_dev_hosts.py --print-inventory

Only the derived guest entries are ever emitted, never the node's own entry.
Unlike ``inventory.json``, which also carries keys no guest implies (``tags``,
``crowdsec_role``, ``wg_address``) and would lose them to a redirect,
``dev_inventory.json`` holds nothing the table does not derive, so redirecting
over it reproduces the file::

    uv run python scripts/reinitilize_dev_hosts.py \
        --print-inventory > dev_inventory.json

The entries come out in table order -- ascending VMID, so ``dev-alpine325``
first -- where the file happens to hold them the other way round; the document
is the same either way.

Each guest's VMID is pinned as the first field of its table entry, the roster
running 119-121 from ``dev-alpine325`` upwards -- the gap between the demo
guests (111-117) and the templates (1001-1007), so nothing is displaced. The
node is never asked which number is free: the recipe's ``export VM_ID=$(pvesh
get /cluster/nextid)`` -- the ``QemuNextVmId`` fact -- is a prediction read
before the deploy is applied, so the three clones of one deploy would all be
handed the same number and the second ``qm clone`` would fail -- and even run
one clone per deploy, ``nextid`` hands out a *new* number every time, so the
script could never address the same guest twice. A pinned VMID is what lets the
destroy phase and the clone phase name the same guest, run after run.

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
holds, and before the destroy phase runs that name is still held by the guest
being replaced.

The images in the table are provenance -- the cloud images the templates were
imported from. This script imports nothing; it clones what is already there.

Every template also carries ``searchdomain: example.com``, and PVE folds that
into the cloud-init user-data it generates: ``hostname: dev-alma10`` plus
``fqdn: dev-alma10.example.com``. What the guest then writes to ``/etc/hostname``
depends on the cloud-init in the image: the EL image ships cloud-init 24.4,
which prefers the FQDN, while Ubuntu 26.04's cloud-init 26.2 and the Alpine
image's 26.2.1 prefer the short name. The configuration phase therefore deletes
``searchdomain`` besides setting ``name``: with no search domain PVE emits
``fqdn: dev-alma10``, and every cloud-init writes the plain name, so an in-guest
``uname -n`` matches the inventory alias on all three families. In this fleet
the delete is materially about ``dev-alma10`` -- the one EL guest, and the one
that would otherwise answer as its FQDN; on the other two it brings the
user-data into line with the rest of the fleet. PVE rebuilds that ISO on
``qm start`` whenever the config is newer than the attached one: ``qm set`` by
itself leaves it alone, and ``qm reboot`` never detaches it. A clone this script
has just configured therefore reseeds itself, but a guest that already existed
needs a cold cycle: ``--reseed`` stops and then starts the selected guests, which
is the recipe's own ``qm stop``/``qm start`` pair. It is a request rather than a
reconciliation: it cycles every named guest whether or not the seed has drifted,
so pass it only when the seed is known stale. What a delete on a *running* guest
does leave behind is worth knowing: PVE copies the old value into a
``[special:cloudinit]`` section of the conf, which ``qm config`` does not print,
so the config phase sees no drift and converges -- only the next cold start
clears the section.

``--guest NAME`` (repeatable) narrows the run to the named guests: only their
VMIDs are destroyed and rebuilt, and the guests that are not named are not
touched at all -- which is how one guest is redone without wiping the other two.
Nothing is sent unless ``--apply`` is given. After a real run the guests boot
with ``ip=dhcp`` through cloud-init, so they answer SSH a few seconds after
``qm start`` returns. Run it with::

    uv run python scripts/reinitilize_dev_hosts.py
    uv run python scripts/reinitilize_dev_hosts.py --apply
    uv run python scripts/reinitilize_dev_hosts.py --print-inventory

To reseed a guest the node already has::

    uv run python scripts/reinitilize_dev_hosts.py --apply --reseed \
        --guest dev-alma10

Every ``--apply`` is therefore a genuine rebuild: the destroy phase clears each
selected guest's pinned VMID (``qm destroy --purge``, which frees the name too),
so the clone phase re-clones it fresh from its template instead of
short-circuiting on a VMID the node already holds. It is destructive -- every
in-guest change on the selected guests is erased -- which is why the default run
is a preview and nothing is sent without ``--apply``.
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
    """One dev guest: its VMID, its template, and how it is addressed once built.

    Attributes:
        vmid: The VMID the guest is built at, pinned rather than asked of the node.
        template: The VMID of the pre-existing template to clone.
        name: The guest name, which is also the inventory host name.
        mac: The static address the router's DHCP table binds to it.
        image: The cloud image the template was imported from.
        family: The inventory ``family`` of the resulting host.
    """

    vmid: int
    template: int
    name: str
    mac: str
    image: str
    family: str


# ``BC:24:11`` is the range this node hands its guests, and the trailing
# ``00:01:NN`` is the address's last octet written as digits, so the MAC below is
# what makes ``dev-alpine325`` 192.168.0.119 -- the address ``dev_inventory.json``
# lists for it, and likewise for the other two. The VMID each entry opens with is
# written out rather than derived from that MAC, so the number a guest is built
# at is the table's own decision. The templates on the node answer to
# ``alma10-Template`` and its kin, each with the template's own MAC on ``net0``
# -- which is the reason every clone is re-pointed rather than inherited.
GUESTS: tuple[Guest, ...] = (
    Guest(
        119,
        1006,
        "dev-alpine325",
        "BC:24:11:00:01:19",
        "alpine-3.25.0-x86_64-cloudinit-r0.qcow2",
        "Alpine",
    ),
    Guest(
        120,
        1003,
        "dev-ubuntu26",
        "BC:24:11:00:01:20",
        "ubuntu-26.04-server-cloudimg-amd64.img",
        "Ubuntu",
    ),
    Guest(
        121,
        1001,
        "dev-alma10",
        "BC:24:11:00:01:21",
        "AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2",
        "RedHat",
    ),
)


def octet(mac: str) -> int:
    """The last octet of the IPv4 address a ``BC:24:11`` guest MAC is bound to."""
    return int("".join(mac.split(":")[-2:]))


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
    """VMIDs as a phase title can carry them: ``119, 120``."""
    return ", ".join(str(value) for value in values)


def guest_inventory() -> list[dict]:
    """The ``dev_inventory.json`` roster this table implies, validated on the way out.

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


def destroy_guests(
    host: Host, *, guests: tuple[Guest, ...]
) -> Generator[OperationRequest]:
    """Destroy the selected guests at the VMIDs the table pins, stopping each one.

    ``present=False`` is ``qm destroy --purge``, and the operation yields the
    ``qm stop`` it needs first because ``qm destroy`` refuses a running guest.
    The table is taken at its word: every guest it lists may already exist, so
    every one of them is destroyed -- and a VMID the node never held reports no
    change, so a guest that is not there costs nothing. Clearing the VMID is
    what lets the clone phase rebuild the guest from its template rather than
    short-circuit, and it erases every in-guest change on it.
    """
    for guest in guests:
        yield op(
            qm.vm,
            name=f"Destroy VM {guest.vmid} ({guest.name})",
            vmid=guest.vmid,
            present=False,
            purge=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def clone_templates(
    host: Host, *, guests: tuple[Guest, ...]
) -> Generator[OperationRequest]:
    """Clone each template to the guest's pinned VMID.

    The name stays out of the clone on purpose: ``qm.clone`` refuses a name
    another guest on the node holds, and the facts this phase reads were taken
    before the destroy phase ran. ``configure_guests`` names each clone once the
    guest it replaces is gone, from the same table. A VMID the node still holds
    reports no change rather than re-cloning over it.
    """
    for guest in guests:
        yield op(
            qm.clone,
            name=f"Clone VM {guest.template} as {guest.name}",
            vmid=guest.vmid,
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
            vmid=guest.vmid,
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
            vmid=guest.vmid,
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
            vmid=guest.vmid,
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
            vmid=guest.vmid,
            running=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


#: What ``run()`` wants from a phase: a callable taking the host.
Phase = Callable[[Host], Generator[OperationRequest]]


def phases(
    guests: tuple[Guest, ...], reseed: bool
) -> tuple[tuple[str, Phase], ...]:
    """The run as ordered phases, each applied in its own ``run()``.

    Every phase is bound to ``guests``, so ``--guest`` narrows all of them at
    once. The destroy phase clears each selected guest's pinned VMID, freeing it
    so the clone phase re-clones from template instead of skipping. The start is
    always last; ``--reseed`` puts a stop phase ahead of it, which is the only
    way the cold cycle survives the pre-deploy facts a single deploy would read.
    """
    built: list[tuple[str, Phase]] = [
        (
            f"Destroying VMs {_join(guest.vmid for guest in guests)}",
            _bound(destroy_guests, guests),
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


def whole_flow(guests: tuple[Guest, ...], reseed: bool) -> Phase:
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
        for _, phase in phases(guests, reseed):
            yield from phase(host)

    return flow


def show_roster(guests: tuple[Guest, ...]) -> None:
    """Print the guest entries as ``dev_inventory.json`` would hold them.

    The whole roster every time -- that is the document the file is reconciled
    against -- followed by the guests this particular run touches.
    """
    print("== Guest inventory ==")
    print(json.dumps(guest_inventory(), indent=2))
    print(f"\nGuests this run touches: {', '.join(guest.name for guest in guests)}")


async def show_guests(label: str) -> None:
    """Print the cluster's guest inventory, outside any deploy, as read-only context."""
    host = Host.from_inventory(NODE)
    try:
        gathered = await gather_fact([host], qm.QemuVms, sudo=SUDO, su=SU, doas=DOAS)
    finally:
        await host.aclose()
    vms = gathered[host.name]
    print(f"== {label}: cluster guest inventory ==")
    if not vms:
        print("  the cluster holds no guests")
        return
    for vmid in sorted(vms):
        entry = vms[vmid]
        print(
            f"  {vmid:>6} {entry['name']:<20} {entry['status']:<10}"
            f"  {entry['node']:<12}"
            f"  mem={entry['mem_mib']:>7.1f}MiB"
            f"  bootdisk={entry['bootdisk_gib']:>6.2f}GiB"
        )


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="Rebuild the dev guests on the node.")
    cli.add_argument("--apply", action="store_true", help="change the node")
    cli.add_argument(
        "--reseed",
        action="store_true",
        help="stop then start the guests so cloud-init rebuilds their seed",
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
            plans, _, _ = await run(INVENTORY, whole_flow(guests, args.reseed), dry=True)
            print("\n== Preview (dry=True; nothing is sent) ==")
            print(format_plan(plans))
            print(
                "\nPreview only; pass --apply to destroy the listed guests and "
                "rebuild them."
            )
            return

        for title, phase in phases(guests, args.reseed):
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
