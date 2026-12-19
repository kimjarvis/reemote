# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision iptables and ipset on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``iptables`` module drives the ``iptables``/``iptables-save``/
``iptables-restore``/``ipset`` clients and deliberately does not install them
(the baseline's ``requires_command`` gating is dropped, so a missing binary
surfaces as ``CommandNotFoundError`` rather than a silently empty fact), and
not every target host ships them -- the Ubuntu host lacks ``ipset``.

The other example scripts in this directory assume iptables and ipset are
already present on their hosts and do not call this script to install them;
they only import utility functions such as :func:`inventory_parser` from here.
Run this script separately to provision the hosts before the examples, or
deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions the
``iptables`` and ``ipset`` packages on the ``"Ubuntu"`` and ``"RedHat"``
families. ``--present False`` (``-p False``, also accepted as ``-p=False``)
reverses the transaction, less the one name the keep rule below excludes: the
teardown removes only ``ipset`` and keeps ``iptables``. The ``"Alpine"``
family has no netfilter, so no iptables example runs there and this helper
contacts no Alpine host at all.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y iptables ipset    # Ubuntu
    sudo dnf -y install iptables ipset        # RedHat

Each is a real operation: the deploy yields its family's ``*.packages`` request
(the two package names above, elevated), driven by ``run`` over the default
``Host.from_inventory`` factory, so it installs over the real SSH transport and
is idempotent on that manager's installed-packages fact -- a host that already
has both packages plans no change and sends nothing. The package names are the
same on both families; only the package manager differs below.

Deprovisioning reverses the same transaction with ``present=False``
(``purge=True`` on apt)::

    sudo apt-get purge -y ipset    # Ubuntu
    sudo dnf -y remove ipset       # RedHat

One package-scoped difference, following the base-image rule of the sweep
contract. That rule answers a per-image question -- was this package here before
this directory ran -- rather than a per-family one, and for ``iptables`` the
answer is yes on every demo image: the AlmaLinux install-time evidence shows
``ipset`` arriving with the sweep while ``iptables`` predates it, and the Ubuntu
images ship the deb carrying the very binary this directory's examples read, so
a freshly initialised Ubuntu host answers ``/usr/sbin/iptables`` present and
``ipset`` absent. Provisioning's ``iptables`` half was therefore a fact-gated
no-op on both families, and purging it would leave the hosts not at but *below*
their pre-sweep state, taking away a dependency other directories never install:
podman's netavark reaches for the ``iptables`` binary when it selects the
iptables firewall driver -- 1.4.0, the Ubuntu 24.04 packaged version, does --
and a container without it dies in network setup with ``netavark: No such file
or directory``, and the firewalld examples and ``examples/roles/firewall.py``
shell the client out directly. Both removal tuples therefore name only
``ipset``. Neither family's ruleset state needs a step: ``iptables``/``ipset``
rules live in the kernel, and the examples undo what they add.

The deploys carry no ``when`` guard: the family is selected *before* the
deploy runs, because each needs its own package manager. :func:`provision_iptables`
and :func:`deprovision_iptables` group the inventory by ``family`` and drive
only the matching deploy, so a host is contacted exactly once and by the
manager that exists on it, and an entry of any other family -- an Alpine one --
is left alone entirely. Both families elevate with ``sudo``, which writes the
package manager's root-owned state database.

The module is importable (for example ``from provision_iptables import
inventory_parser``) and also a standalone program. Pass the inventory file
with ``--inventory`` (``-i``) and the desired state with ``--present``
(``-p``), for example::

    uv run python examples/modules/iptables/provision_iptables.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_iptables.py`` rather than ``install.py`` or ``provision.py``: the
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
    apt,
    dnf,
    op,
    run,
    validate_inventory,
)

# Families the iptables examples cover; an inventory entry of any other family
# is left alone entirely. Alpine has no netfilter.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The packages every iptables example needs: the ``iptables``/``ip6tables``
# binaries (and their ``-save``/``-restore`` wrappers) plus ``ipset`` for the
# set operation and the ``match_set`` rule. One name on both families; only the
# package manager differs below. A module-level tuple, so the request kwargs
# stay hashable and identical in the prepare and apply phases.
IPTABLES_PACKAGES = ("iptables", "ipset")

# The install-set name every demo image owns, so no family's teardown names it
# for removal (see the module docstring): purging the ``iptables`` deb or RPM
# would put a host below its pre-provision state and break netavark's network
# setup.
KEEP_PACKAGES = ("iptables",)

# What each family's teardown actually removes: the install set minus the
# image-owned name, i.e. the ``ipset`` the provisioner really adds.
REMOVED_PACKAGES = tuple(
    name for name in IPTABLES_PACKAGES if name not in KEEP_PACKAGES
)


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
    """Build the parser shared by the iptables examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_iptables_apt(host: Host) -> Generator[OperationRequest]:
    """Install ``iptables`` and ``ipset`` with ``apt.packages``.

    The Ubuntu half. ``apt.packages`` is idempotent on the ``AptPackages``
    fact: a host that already has both debs plans no change. Installing writes
    the root-owned dpkg database, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install``.
    """
    yield op(
        apt.packages,
        name="Install iptables and ipset",
        packages=IPTABLES_PACKAGES,
        sudo=True,
    )


def install_iptables_dnf(host: Host) -> Generator[OperationRequest]:
    """Install ``iptables`` and ``ipset`` with ``dnf.packages``.

    The RedHat half: ``dnf.packages`` is idempotent on the installed-packages
    fact, and the ``iptables``/``ipset`` RPMs resolve on Enterprise Linux. The
    transaction writes the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install iptables and ipset",
        packages=IPTABLES_PACKAGES,
        sudo=True,
    )


def remove_ipset_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the ipset deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove ipset",
        packages=REMOVED_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_ipset_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the ipset RPM, keeping the image-owned iptables package."""
    yield op(
        dnf.packages,
        name="Remove ipset",
        packages=REMOVED_PACKAGES,
        present=False,
        sudo=True,
    )


# Each inventory family's provisioning deploy -- its package manager, elevated
# with sudo, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_iptables_apt,
    "RedHat": install_iptables_dnf,
}

# Each family's teardown deploy, keyed exactly like PROVISIONERS: Ubuntu and
# RedHat only, no Alpine entry.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_ipset_apt,
    "RedHat": remove_ipset_dnf,
}


async def provision_iptables(inventory: list[dict[str, Any]]) -> None:
    """Install iptables and ipset on every Ubuntu and RedHat host.

    One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have, and an entry of an
    unknown family is left alone entirely. Returns nothing and prints nothing --
    it is a pure helper; the caller owns the output. Each ``run`` drives its
    deploy to completion over the real SSH transport and closes the hosts it
    opened. With no host of a family in the inventory that family's step is
    skipped.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_iptables(inventory: list[dict[str, Any]]) -> None:
    """Remove the sweep-installed ipset package on supported hosts.

    The mirror of :func:`provision_iptables`: group by ``family``, ``run`` that
    family's removal deploy from :data:`DEPROVISIONERS`, leave unknown families
    alone. The two deploys remove the same name, because the other install-set
    member belongs to every demo image. Returns nothing and prints nothing --
    it is a pure helper; the caller owns the output. Same error contract as
    provisioning.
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
        help="whether iptables should be present (True) or absent (False)",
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
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to "
            f"{action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} iptables on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_iptables(inventory)
        else:
            await deprovision_iptables(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== iptables ready (iptables --version runs on the host) ==")
    else:
        print(
            "== ipset removed, iptables kept (image-owned; "
            "host back to its pre-provision state) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
