# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the hardware tools the fact examples read, on every family.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for ``hardware_cpu_info.py``, ``hardware_lsblk.py``,
``hardware_memory.py`` and ``hardware_swap_enabled.py``: those four facts shell
out to ``lscpu``, ``lsblk``, ``vmstat`` and ``swapon --show``, and the
``hardware`` namespace deliberately ships no ``requires_command`` gate for any of
them -- a missing binary exits 127 and surfaces as ``CommandNotFoundError``
instead of an empty fact. The Alpine demo base image has none of the four: BusyBox
carries no ``lscpu``/``lsblk``/``vmstat`` at all, and its ``swapon`` applet
rejects ``--show`` outright (exit 1), so an unguarded gather against an Alpine
host would abort on the first read. This module installs the tools first -- on
every host family the shared inventory holds, because all four examples run on
all three of them.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y util-linux procps     # Ubuntu
    sudo dnf -y install util-linux procps-ng      # RedHat
    doas apk add util-linux procps                # Alpine

Each is a real operation: the deploy yields its family's ``*.packages`` request
(``packages`` set to those names above, elevated), driven by ``run`` over the
default ``Host.from_inventory`` factory, so it installs over the real SSH
transport and is idempotent on that manager's installed-packages fact -- a host
that already has the packages plans no change and sends nothing. Ubuntu and
Enterprise Linux ship both packages in their base install, so the step is a
no-op there and only Alpine does real work; ``util-linux`` owns ``lscpu``,
``lsblk`` and ``swapon`` on all three families, while ``vmstat`` belongs to
``procps`` (Debian/Alpine) and ``procps-ng`` (Enterprise Linux).

The three deploys carry no ``when`` guard: the family is selected *before* the
deploy runs, because each half needs its own package manager and its own
escalator. ``provision_hardware`` groups the inventory by ``family`` and drives
only the matching deploy, so a host is contacted exactly once and by the manager
that exists on it. Elevation differs the same way: ``apt``/``dnf`` write a
root-owned package database that ``sudo`` reaches, while the Alpine host has no
``sudo`` installed at all -- ``sudo apk add`` would die with ``sh: sudo: not
found`` before reaching ``apk`` -- so its request is flagged ``doas=True`` and the
driver runs passwordless ``doas -n``.

The remaining nine facts need nothing here: ``BlockDevices`` (``df``),
``Cpus`` (``getconf``), ``DiskStats`` (``/proc/diskstats``),
``DmiInfo`` (``/sys/class/dmi/id``), ``Ipv4Addrs``/``Ipv6Addrs``/
``NetworkDevices`` (``ip``) and ``DefaultIpv4Address`` (``ip route``) all run out
of the box on the three families, and ``SmbiosInfo`` wraps ``dmidecode`` in a
``|| true`` chain that reads ``{}`` where the tool is absent. Those examples
gather without this step.

The module is importable (``from provision_hardware import provision_hardware``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/hardware/provision_hardware.py

The basename is deliberately ``provision_hardware.py`` rather than ``install.py``
or ``provision.py``: the flatpak and server example directories already own those
module names, and the offline example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against the
wrong directory's cached helper.
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    dnf,
    op,
    run,
    validate_inventory,
)

# The Ubuntu debs that put ``lscpu``/``lsblk``/``swapon`` (util-linux) and
# ``vmstat`` (procps) on the PATH. A module-level tuple, so the request kwargs
# stay hashable and identical in the prepare and apply phases.
UBUNTU_HARDWARE_PACKAGES = ("util-linux", "procps")

# The Enterprise Linux RPMs: ``util-linux`` owns the same three tools, and the
# procps package is named ``procps-ng`` there.
REDHAT_HARDWARE_PACKAGES = ("util-linux", "procps-ng")

# The Alpine apks: BusyBox ships neither ``lscpu`` nor ``lsblk`` nor a
# ``swapon --show``, and no ``vmstat`` at all, so both packages are real work
# on the base image.
ALPINE_HARDWARE_PACKAGES = ("util-linux", "procps")


def install_hardware_tools_apt(host: Host) -> Generator[OperationRequest]:
    """Install the hardware tools with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has both debs (every Ubuntu base
    image does) plans no change. Installing writes system state, so the request
    is flagged ``sudo=True`` and the driver elevates the rendered
    ``apt-get -y ... install util-linux procps``.
    """
    yield op(
        apt.packages,
        name="Install util-linux and procps",
        packages=UBUNTU_HARDWARE_PACKAGES,
        sudo=True,
    )


def install_hardware_tools_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the hardware tools with ``dnf.packages``.

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, and Enterprise Linux names the procps package
    ``procps-ng``. Both RPMs are part of the base install, so the request
    normally plans no change. The transaction writes the root-owned rpm
    database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install util-linux and procps-ng",
        packages=REDHAT_HARDWARE_PACKAGES,
        sudo=True,
    )


def install_hardware_tools_apk(host: Host) -> Generator[OperationRequest]:
    """Install the hardware tools with ``apk.packages``.

    Alpine's half of the step: the BusyBox base image carries no
    ``lscpu``/``lsblk``/``vmstat`` and a ``swapon`` without ``--show``, so
    ``util-linux`` and ``procps`` are what the four tool-backed facts actually
    need there. ``apk.packages`` is idempotent on ``ApkInstalledPackages``. The
    request is flagged ``doas=True`` rather than ``sudo=True``: the Alpine host
    has no ``sudo``, and the driver runs the passwordless ``doas -n apk add``
    that its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install util-linux and procps",
        packages=ALPINE_HARDWARE_PACKAGES,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager, its
# tool-providing packages and its escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_hardware_tools_apt,
    "RedHat": install_hardware_tools_dnf,
    "Alpine": install_hardware_tools_apk,
}


async def provision_hardware(inventory: list[dict[str, Any]]) -> None:
    """Install the hardware tools on every host of the three supported families.

    The shared prerequisite the four tool-backed fact examples await before their
    own gather. One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no host
    is contacted by a package manager it does not have, and an entry of an unknown
    family is left alone entirely. Returns nothing and prints nothing -- it is a
    pure helper; the caller (an example's ``main`` or this module's) owns the
    output.

    Each ``run`` drives its deploy to completion over the real SSH transport and
    closes the hosts it opened. An unreachable host or a rejected escalation
    raises ``HostConnectionError`` / ``PrivilegeError``; a failed install raises
    ``CommandError`` naming the host and the package command. With no host of a
    family in the inventory that family's step is skipped.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    provisioned = False
    for family in PROVISIONERS:
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if not hosts:
            continue
        provisioned = True
        print(
            f"== Provisioning hardware tools on the {family} hosts: "
            f"{', '.join(hosts)} =="
        )
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_hardware(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== hardware tools ready (lscpu/lsblk/vmstat/swapon --show run) ==")


if __name__ == "__main__":
    asyncio.run(main())
