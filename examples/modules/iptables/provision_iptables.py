# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision iptables (and ipset) on the Ubuntu and RedHat demo hosts.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script in ``examples/modules/iptables/``: the
reemote ``iptables`` module drives the ``iptables``/``iptables-save``/
``iptables-restore``/``ipset`` clients and deliberately does not install them
(the baseline's ``requires_command`` gating is dropped, so a missing binary
surfaces as ``CommandNotFoundError`` rather than a silently empty fact), and
not every target host ships them -- the Ubuntu host lacks ``ipset``. Every
fact read and every command the examples send would therefore fail before
doing anything on that host, so this module installs the tooling first -- on
every host family the examples run against, the ``"Ubuntu"`` and ``"RedHat"``
families. The ``"Alpine"`` family has no netfilter, so no example runs there
and this helper contacts no Alpine host at all.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y iptables ipset    # Ubuntu
    sudo dnf -y install iptables ipset        # RedHat

Each is a real operation: the deploy yields its family's ``*.packages`` request
(the two package names above, elevated), driven by ``run`` over the default
``Host.from_inventory`` factory, so it installs over the real SSH transport and
is idempotent on that manager's installed-packages fact -- a host that already
has both packages plans no change and sends nothing. The package names are the
same on both families; only the package manager differs below.

The two deploys carry no ``when`` guard: the family is selected *before* the
deploy runs, because each needs its own package manager. ``provision_iptables``
groups the inventory by ``family`` and drives only the matching deploy, so a
host is contacted exactly once and by the manager that exists on it, and an
entry of any other family -- an Alpine one -- is left alone entirely. Both
families elevate with ``sudo``, which writes the package manager's root-owned
state database.

The module is importable (``from provision_iptables import provision_iptables``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/iptables/provision_iptables.py

The basename is deliberately ``provision_iptables.py`` rather than
``install.py`` or ``provision.py``: the flatpak and server example directories
already own those module names, and the offline example harness imports every
example in one process, where a reused basename would resolve ``from ...
import`` against the wrong directory's cached helper.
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
    apt,
    dnf,
    op,
    run,
    validate_inventory,
)

# The packages every iptables example needs: the ``iptables``/``ip6tables``
# binaries (and their ``-save``/``-restore`` wrappers) plus ``ipset`` for the
# set operation and the ``match_set`` rule. One name on both families; only the
# package manager differs below. A module-level tuple, so the request kwargs
# stay hashable and identical in the prepare and apply phases.
IPTABLES_PACKAGES = ("iptables", "ipset")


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


# Each inventory family's provisioning deploy -- its package manager, elevated
# with sudo, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_iptables_apt,
    "RedHat": install_iptables_dnf,
}


async def provision_iptables(inventory: list[dict[str, Any]]) -> None:
    """Install iptables and ipset on every Ubuntu and RedHat host.

    The shared prerequisite every iptables example awaits before its own logic.
    One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have, and an entry of an
    unknown family is left alone entirely. Returns nothing and prints nothing --
    it is a pure helper; the caller (an example's ``main`` or this module's)
    owns the output. Each ``run`` drives its deploy to completion over the real
    SSH transport and closes the hosts it opened. With no host of a family in
    the inventory that family's step is skipped.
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
        print(f"== Provisioning iptables on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to "
            "provision =="
        )
        return

    try:
        await provision_iptables(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== iptables ready (iptables --version runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
