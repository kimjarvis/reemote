# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the netplan generator on the demo hosts before the netplan examples run.

This is a *usage* example, not part of the library. It is the shared prerequisite
step for the scripts under ``examples/modules/netplan/`` that drive the ``netplan``
command line and manage ``/etc/netplan``: the config-reading facts
(``NetplanConfig``, ``NetplanRenderer``) shell out to ``netplan get``, the
write/apply operations run ``netplan generate``/``netplan apply`` when they
validate, and every managed file lives under ``/etc/netplan``. The reemote
``netplan`` namespace deliberately does not install the tool -- the module owns
drop-ins and CLI calls, nothing else -- so on a host that ships no netplan a
``netplan get`` exits 127 and the fact or operation raises ``CommandNotFoundError``
rather than answering. This helper makes the generator (and its configuration
directory) available, so the examples demonstrate the real read/write flow instead
of a missing-tool error.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y netplan.io   # Ubuntu: the deb is already the default
    sudo dnf -y install epel-release     # RedHat: the repo that carries netplan
    sudo dnf -y install netplan          # RedHat (via dnf.packages)

Ubuntu ships netplan as its own network configuration generator, so the
``netplan.io`` deb is normally already installed and this request is idempotent on
the ``AptPackages`` fact -- a converged host plans no change and sends nothing.
Enterprise Linux uses NetworkManager and carries no netplan in its base
repositories, so the RedHat deploy installs ``epel-release`` as a leading request
in the same generator before the ``netplan`` RPM -- one ``dnf`` transaction cannot
see the repository file another transaction of that same run writes, hence two
ordered requests rather than one, and the install passes ``update=True`` so the
newly enabled EPEL metadata is refreshed before ``netplan`` is resolved.

The ``"Alpine"`` family is deliberately absent from :data:`PROVISIONERS`. netplan
is not an Alpine tool: the apk indexes answer ``No matching packages found`` for
``netplan`` (verified on the 3.22 and 3.25 demo hosts), so there is nothing there
to install, and the directory's examples guard themselves to Ubuntu and RedHat
(``is_netplan_host``) -- an Alpine entry is never asked to run a ``netplan``
command and the helper contacts no host of a family it does not know.

Every request writes the root-owned package database, so all are flagged
``sudo=True``; both target families ship ``sudo`` (unlike the sudo-less Alpine
image). ``provision_netplan`` groups the inventory by ``family`` and drives only
the matching deploy, so no host is contacted by a package manager it does not have.

The module is importable (``from provision_netplan import provision_netplan``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/netplan/provision_netplan.py

The basename is deliberately ``provision_netplan.py`` rather than ``provision.py``:
the server example directory owns that module name, and the offline example harness
imports every example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper. It is
self-contained for the same reason -- it does not import another directory's helper,
since the harness re-imports each example with only its own directory on ``sys.path``.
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

# The Ubuntu deb that owns the ``netplan`` executable and the ``/etc/netplan``
# directory. Ubuntu's default generator, so on a stock server host this request is
# already satisfied and plans no change. A module-level tuple keeps the request
# kwargs hashable and identical across the prepare and apply phases.
UBUNTU_NETPLAN_PACKAGES = ("netplan.io",)

# The EPEL repository-release package, enabled on Enterprise Linux before netplan so
# the RPM resolves there on a bare EL9/EL10 host.
EPEL_PACKAGES = ("epel-release",)

# The Enterprise Linux RPM for the same step, which lives in EPEL rather than the
# base repositories -- hence the leading ``epel-release`` request below.
REDHAT_NETPLAN_PACKAGES = ("netplan",)


def install_netplan_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Ensure Ubuntu's ``netplan.io`` deb with ``apt.packages``.

    A branch-free deploy yielding one request, so the prepare and apply sequences
    match. ``apt.packages`` is idempotent on the ``AptPackages`` fact: a host that
    already has the deb (every stock Ubuntu server) plans no change and sends
    nothing. Installing writes the root-owned APT state, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install netplan",
        packages=UBUNTU_NETPLAN_PACKAGES,
        sudo=True,
    )


def install_netplan_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install the netplan RPM with ``dnf.packages``.

    Two ordered requests in one branch-free deploy, so the prepare and apply
    sequences match: the ``epel-release`` transaction first, then the ``netplan``
    install, which passes ``update=True`` to refresh the metadata the new
    repository joined before resolving the package. Both write the root-owned rpm
    database, hence ``sudo=True``; each is idempotent on the installed-packages
    fact, so a converged host plans no change.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install netplan",
        packages=REDHAT_NETPLAN_PACKAGES,
        update=True,
        sudo=True,
    )


# Each inventory family's provisioning deploy -- its package manager and its
# netplan package. ``"Alpine"`` has no entry: apk carries no netplan on any branch,
# so there is nothing to install and the examples never ask an Alpine host to run a
# ``netplan`` command.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_netplan_ubuntu,
    "RedHat": install_netplan_redhat,
}


async def provision_netplan(inventory: list[dict[str, Any]]) -> None:
    """Install the netplan generator on every Ubuntu and RedHat host.

    The shared prerequisite the netplan examples await before their own logic. The
    inventory is grouped by ``family`` and each family runs only its own deploy from
    :data:`PROVISIONERS`, so no host is contacted by a package manager it does not
    have; an entry of an unknown family -- the Alpine host -- is left alone entirely.
    Each ``run`` owns and closes its hosts. Returns nothing and prints nothing -- it
    is a pure helper; the caller (an example's ``main`` or this module's) owns the
    output.

    An unreachable host or a rejected sudo credential raises ``HostConnectionError``
    / ``PrivilegeError``; a failing package transaction raises ``CommandError``
    naming the host and the command. With no host of a family in the inventory that
    family's step is skipped.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await run(entries, deploy)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    provisioned = False
    for family in PROVISIONERS:
        hosts = [entry["host"] for entry in inventory if entry.get("family") == family]
        if not hosts:
            continue
        provisioned = True
        print(
            f"== Provisioning netplan on the {family} hosts: {', '.join(hosts)} =="
        )
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        await provision_netplan(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== netplan ready (netplan --version runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
