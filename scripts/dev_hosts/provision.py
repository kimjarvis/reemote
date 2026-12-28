# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Rebuild the dev guests on the Proxmox node with the ``qm`` module.

This is the wave form of ``scripts/reinitilize_dev_hosts.py``. It destroys
whatever the node holds at each guest's pinned VMID (119-121) and rebuilds one
guest per template: a full clone, re-pointed at the MAC the router binds to its
address, grown to 32G, then started. ``run_waves`` applies each request before
pulling the next, so the destroy lands before the clone that reads the target
VMID as free, and the clone lands before the configuration that names it -- the
script's separate ``run()`` per phase exists only because ``run()``
materializes every request against facts as they were before it.

The three guests are the small fleet ``dev_inventory.json`` describes: one
guest per OS family, ``dev-alpine325``, ``dev-ubuntu26`` and ``dev-alma10``.
They clone the templates the demo fleet's three families span -- 1006, 1003 and
1001 -- rather than the template VMIDs matching the guest VMIDs. The roster is
read from the JSON file named by the required ``guests_file`` role variable
(``guests/development_guests.json`` for the dev fleet), and
``scripts/create_inventory.py`` derives the host inventory from that same
roster, so the files and the VMs cannot drift.

Each guest's VMID is pinned as the first field of its table entry, the roster
running 119-121 from ``dev-alpine325`` upwards, so the destroy and clone
requests address the same guest run after run. The guest name is set by
``qm.config`` rather than by the clone's ``vm_name``: ``qm clone`` refuses a
name another guest on the node already holds, and this wave always destroys the
guest it replaces first.

Every template also carries ``searchdomain: example.com``, which PVE folds
into the cloud-init user-data it generates as ``fqdn: <name>.example.com``.
The configuration step therefore deletes ``searchdomain`` beside setting
``name``, so cloud-init writes the plain hostname on all three families. PVE
rebuilds the seed ISO on ``qm start`` when the config is newer than the
attached one; a clone this wave just configured reseeds itself, and
``reseed=True`` adds the script's ``--reseed`` cold cycle -- a forced stop
before the start -- for a guest whose seed is known stale.

``guests`` narrows the run to the named guests; every guest not named is left
untouched. ``present=False`` is the teardown direction: it destroys the
selected guests and rebuilds nothing, leaving their templates in place.

The node runs Debian with Proxmox VE, which is declared ``Ubuntu`` in the
inventory schema because it is the apt family, and ``root`` is the only login
that owns the ``/var/run/qemu-server`` sockets ``qm`` talks to, so nothing is
elevated. A host outside ``SUPPORTED_FAMILIES`` returns before its first yield
and is never contacted.
"""

import json
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import qm
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; a Proxmox VE node is Debian-based and declared
#: ``Ubuntu`` in the inventory schema. Any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu",)

#: ``qm`` and ``pvesh`` need root on a PVE node, and the inventory login is
#: ``root``, so nothing is elevated. An unprivileged login must set these.
SUDO = False
SU = False
DOAS = False

BRIDGE = "vmbr0"
DRIVE = "scsi0"
DISK_SIZE = "32G"

#: Dropped from every guest so cloud-init is handed a hostname with no domain
#: attached to it.
DROP_KEYS = ("searchdomain",)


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


# The roster lives under ``guests/``, named by the required ``guests_file`` role
# variable; a relative name resolves against the current working directory.
# ``BC:24:11`` is the range this node hands its guests, and the trailing
# ``00:01:NN`` is the address's last octet written as digits, so each MAC is
# what makes its guest's address match ``dev_inventory.json``. The VMID each
# entry opens with is written out rather than derived from that MAC, so the
# number a guest is built at is the table's own decision.


def _roster_path(guests_file: str) -> Path:
    """Resolve ``guests_file``; relative names are cwd-relative files."""
    return Path(guests_file).expanduser()


def load_guests(guests_file: str) -> tuple[Guest, ...]:
    """Read the guest roster from the JSON file named by ``guests_file``."""
    with _roster_path(guests_file).open(encoding="utf-8") as handle:
        entries = json.load(handle)
    return tuple(Guest(**entry) for entry in entries)


def octet(mac: str) -> int:
    """The last octet of the IPv4 address a ``BC:24:11`` guest MAC is bound to."""
    return int("".join(mac.split(":")[-2:]))


def selected_guests(
    guests: tuple[Guest, ...], names: tuple[str, ...]
) -> tuple[Guest, ...]:
    """The guests this run touches -- the whole roster unless names are given."""
    if not names:
        return guests
    by_name = {guest.name: guest for guest in guests}
    return tuple(by_name[name] for name in names)


class DevHostsProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["dev_hosts.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The JSON file naming the guest roster; a relative name resolves against
    #: the current working directory. Required: the wave has no built-in
    #: roster file.
    guests_file: str

    #: Whether the selected guests should be rebuilt (``True``) or destroyed
    #: (``False``).
    present: bool = True

    #: Whether to stop and then start the rebuilt guests so cloud-init rebuilds
    #: their seed; the source script's ``--reseed``.
    reseed: bool = False

    #: The names of the guests to touch; empty means every guest in the
    #: roster named by ``guests_file``.
    guests: tuple[str, ...] = ()

    @field_validator("guests_file")
    @classmethod
    def _non_empty_guests_file(cls, file_name: str) -> str:
        if not file_name.strip():
            raise ValueError("guests_file must name a JSON file")
        return file_name

    @field_validator("guests")
    @classmethod
    def _known_guests(
        cls, names: tuple[str, ...], info: ValidationInfo
    ) -> tuple[str, ...]:
        """Reject a guest name the named roster does not define."""
        if not names:
            return names
        guests_file = info.data.get("guests_file")
        if guests_file is None:
            return names
        try:
            roster = load_guests(guests_file)
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(
                f"cannot read guest roster from {guests_file!r}: {exc}"
            ) from exc
        known = {guest.name for guest in roster}
        unknown = [name for name in names if name not in known]
        if unknown:
            raise ValueError(
                f"unknown dev guest(s): {', '.join(unknown)}; choose from "
                f"{', '.join(guest.name for guest in roster)}"
            )
        return names


def provision(v: VarsSet[DevHostsProvisionVars]) -> Deploy:
    """Rebuild or destroy the dev guests on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`DevHostsProvisionVars`
            per host (``resolve_vars(DevHostsProvisionVars,
            "dev_hosts.provision", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        guests = selected_guests(load_guests(hv.guests_file), hv.guests)

        if not hv.present:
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
            return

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
        if hv.reseed:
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

    return deploy


__all__ = ["DevHostsProvisionVars", "provision"]
