# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the hardware tools the fact examples read.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for ``hardware_cpu_info.py``,
``hardware_lsblk.py``, ``hardware_memory.py`` and
``hardware_swap_enabled.py``: those four facts shell out to ``lscpu``,
``lsblk``, ``vmstat`` and ``swapon --show``, and the ``hardware`` namespace
deliberately ships no ``requires_command`` gate for any of them -- a missing
binary exits 127 and surfaces as ``CommandNotFoundError`` instead of an empty
fact. The Alpine demo base image has none of the four: BusyBox carries no
``lscpu``/``lsblk``/``vmstat`` at all, and its ``swapon`` applet rejects
``--show`` outright (exit 1), so an unguarded gather against an Alpine host
would abort on the first read. This module installs the tools first -- on every
host family the shared inventory holds, because all four examples run on all
three of them.

The other example scripts in this directory assume the hardware tools are
already present on their hosts and do not call this script to install them;
they only import utility functions such as :func:`inventory_parser` from here.
Run this script separately to provision the hosts before the examples, or
deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions the
tools; ``--present False`` (``-p False``, also accepted as ``-p=False``)
uninstalls them and returns the hosts to their previous state. The shipped
teardown documents a base-image exception rather than a real teardown:
``util-linux`` and ``procps``/``procps-ng`` are image-owned on every demo host
-- the AlmaLinux install-time evidence puts both RPMs at the image build, not
the sweep -- and they are unremovable in practice anyway: ``util-linux``
carries ``mount``/``login``/``agetty`` and ``procps`` the ``ps``/``free`` the
SSH stack itself leans on. On a converged host the provisioner's request was a
fact-gated no-op, so the honest teardown is one too. The :data:`REMOVE_BASE_TOOLS`
flag encodes that: while it is ``False`` (the shipped default) the deprovision
table is empty, ``--present False`` prints the base-image-owned message and
contacts no host. Flip it to ``True`` only on a stripped host that genuinely
lacks these tools, and the family deploys run the mirror removals.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y util-linux procps     # Ubuntu
    sudo dnf -y install util-linux procps-ng      # RedHat
    doas apk add util-linux procps                # Alpine

Deprovisioning (when :data:`REMOVE_BASE_TOOLS` is lifted) is the mirror::

    sudo apt-get purge -y util-linux procps       # Ubuntu
    sudo dnf -y remove util-linux procps-ng       # RedHat
    doas apk delete util-linux procps             # Alpine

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

The module is both importable (``from provision_hardware import provision_hardware``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/hardware/provision_hardware.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_hardware.py`` rather than ``install.py`` or ``provision.py``: the
flatpak and server example directories already own those module names, and the
offline example harness imports every example in one process, where a reused
basename would resolve ``from ... import`` against the wrong directory's cached
helper.
"""

import argparse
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

# Families the hardware examples cover; an inventory entry of any other family
# is left alone entirely, matching the other module provisioners' scope.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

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

# util-linux and procps are core-image packages (see the module docstring);
# removing them drags the login/mount stack. Keep by default.
REMOVE_BASE_TOOLS = False


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the hardware examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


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


def remove_hardware_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the util-linux/procps debs (one fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove util-linux and procps",
        packages=UBUNTU_HARDWARE_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_hardware_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the util-linux/procps-ng RPMs (one fact-gated request)."""
    yield op(
        dnf.packages,
        name="Remove util-linux and procps-ng",
        packages=REDHAT_HARDWARE_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_hardware_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the util-linux/procps apks; ``doas`` on Alpine."""
    yield op(
        apk.packages,
        name="Remove util-linux and procps",
        packages=ALPINE_HARDWARE_PACKAGES,
        present=False,
        doas=True,
    )


# Empty unless the base-image exception above is lifted.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = (
    {
        "Ubuntu": remove_hardware_apt,
        "RedHat": remove_hardware_dnf,
        "Alpine": remove_hardware_apk,
    }
    if REMOVE_BASE_TOOLS
    else {}
)


async def provision_hardware(inventory: list[dict[str, Any]]) -> None:
    """Install the hardware tools on every host of the three supported families.

    The shared prerequisite for the four tool-backed fact examples. One ``run``
    per family, driven by that family's deploy from :data:`PROVISIONERS`: the
    inventory is grouped by ``family`` first, so no host is contacted by a
    package manager it does not have, and an entry of an unknown family is left
    alone entirely. Returns nothing and prints nothing -- it is a pure helper;
    the caller owns the output.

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


async def deprovision_hardware(inventory: list[dict[str, Any]]) -> None:
    """Remove the hardware-inspection tools, if the flag allows it.

    The mirror of :func:`provision_hardware`: group by ``family``, ``run`` that
    family's removal deploy from :data:`DEPROVISIONERS`, and leave unknown
    families alone. With the default :data:`REMOVE_BASE_TOOLS` flag no family is
    listed, so nothing is contacted.
    """
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help=(
            "whether the hardware tools should be present (True) or absent "
            "(False)"
        ),
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    if not args.present and not DEPROVISIONERS:
        print(
            "\n== util-linux/procps are base-image-owned (REMOVE_BASE_TOOLS is "
            "False); nothing to deprovision =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} hardware "
        f"tools on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_hardware(inventory)
        else:
            await deprovision_hardware(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== hardware tools ready "
            "(lscpu/lsblk/vmstat/swapon --show run) =="
        )
    else:
        print(
            "== hardware tools removed "
            "(host back to its pre-provision state) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
