# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision Node.js and npm on the Ubuntu and RedHat demo hosts before the npm examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for ``npm_packages.py`` and ``npm_npm_packages.py``: the
reemote ``npm`` module drives the ``npm`` client and deliberately does not
install it (the baseline's ``requires_command`` gating is dropped, so a missing
npm surfaces as ``CommandNotFoundError`` rather than a silently empty fact), and
no demo host of either family is handed over with a usable ``npm``: the
Enterprise Linux base image ships neither ``node`` nor ``npm``, and Ubuntu
splits the client out of the runtime unless the Node.js build says otherwise.
Every fact read and every command the npm examples send would
therefore fail before doing anything, so this module installs the tooling first
-- on both families the sibling examples run on, because a host without npm
cannot answer either.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y nodejs        # Ubuntu
    sudo dnf -y install nodejs npm        # RedHat

Each is a real operation: the deploy yields its family's ``*.packages`` request
(``packages`` set to the names above, ``sudo=True``), driven by ``run`` over
the default ``Host.from_inventory`` factory, so it installs over the real SSH
transport and is idempotent on that manager's installed-packages fact -- a host
that already has them plans no change and sends nothing. The two families split
the client differently, which is why the tuples differ.

On Enterprise Linux the runtime and the client are two AppStream RPMs --
``nodejs`` (CentOS Stream 9: ``16.20.2``) and ``npm`` (``8.19.4``, requiring that
exact build) -- so both names are asked for, and ``nodejs`` alone would leave the
``npm`` binary the module's commands and fact need missing. nodejs is *also*
offered there as a module; no stream is enabled, because the examples need only
*an* npm and the plain RPM is the shortest path to one.

On Ubuntu the demo host's Node.js build is the NodeSource ``nodejs`` deb the
``nodejs`` role installs, and that deb both owns ``/usr/bin/npm`` and declares
``Provides: npm``/``Conflicts: npm`` -- so the one name puts the client on the
PATH, and adding Ubuntu's own ``npm`` deb to the transaction is precisely what
fails: apt answers ``E: Unable to correct problems, you have held broken
packages`` (exit 100), because that deb pulls the ``node-*`` chain the NodeSource
build carries inside itself. A deploy built on Ubuntu's own ``nodejs`` deb,
which ships the client as a separate ``npm`` package, extends the tuple the same
way the RedHat one does.

Neither deploy configures a repository of its own: the examples only need *an*
npm, any version, and each host's existing sources resolve one -- on the Ubuntu
demo host that means the NodeSource definition the ``nodejs`` role installs,
which is what the ``nodejs`` name resolves to there. A deploy that
must pin a release would add an ``apt.repo``/``dnf.repo`` request for that
NodeSource definition before this step, exactly as that role's migration does,
and the npm operations in the sibling examples are unchanged by whichever build
is installed.

Both families are selected *before* a deploy runs, so neither deploy carries a
``when`` guard: ``provision_npm`` groups the inventory by ``family`` and drives
only the matching deploy, so a host is contacted exactly once and by the manager
that exists on it. Elevation is the same on both -- ``apt``/``dnf`` write a
root-owned package database that ``sudo`` reaches, and unlike the Alpine host
both demo families ship it.

The ``"Alpine"`` family is deliberately absent from :data:`PROVISIONERS`. The
npm examples guard themselves to Ubuntu and RedHat, so an Alpine entry is never
asked to run an npm command and needs no npm installed; the helper contacts no
host of a family it does not know.

The module is importable (``from provision_npm import provision_npm``) and also
runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/npm/provision_npm.py

The basename is deliberately ``provision_npm.py`` rather than ``install.py`` or
``provision.py``: the flatpak and server example directories already own those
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
    apt,
    dnf,
    op,
    run,
    validate_inventory,
)

# The Ubuntu package that puts ``node`` *and* ``npm`` on the PATH: the NodeSource
# ``nodejs`` deb installed on the demo host owns ``/usr/bin/npm`` and provides
# the ``npm`` name, while Ubuntu's separate ``npm`` deb conflicts with it (see the
# module docstring). A module-level tuple, so the request kwargs stay hashable and
# identical in the prepare and apply phases.
UBUNTU_NPM_PACKAGES = ("nodejs",)

# The two Enterprise Linux RPMs for the same step, both from AppStream: there the
# client really is a separate package, so ``npm`` rides beside ``nodejs``.
REDHAT_NPM_PACKAGES = ("nodejs", "npm")


def install_nodejs_and_npm_apt(host: Host) -> Generator[OperationRequest]:
    """Install the Node.js runtime and the npm client with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install nodejs``. The
    request names only the runtime because the installed build ships the client
    inside it; Ubuntu's separate ``npm`` deb would break the transaction.
    """
    yield op(
        apt.packages,
        name="Install nodejs and npm",
        packages=UBUNTU_NPM_PACKAGES,
        sudo=True,
    )


def install_nodejs_and_npm_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the Node.js runtime and the npm client with ``dnf.packages``.

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, and the AppStream ``nodejs``/``npm`` pair resolves
    on Enterprise Linux without a module stream or a NodeSource repository --
    there the client is its own RPM, so both names are asked for. The
    transaction writes the root-owned rpm database, hence ``sudo=True``; the
    metadata read needs the same elevation on a host that carries a
    third-party repository.
    """
    yield op(
        dnf.packages,
        name="Install nodejs and npm",
        packages=REDHAT_NPM_PACKAGES,
        sudo=True,
    )


# Each inventory family's provisioning deploy -- its package manager and its
# ``npm``-providing packages, frozen into one request each. ``"Alpine"`` has no
# entry: the npm examples skip that family, so nothing is installed on it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_nodejs_and_npm_apt,
    "RedHat": install_nodejs_and_npm_dnf,
}


async def provision_npm(inventory: list[dict[str, Any]]) -> None:
    """Install Node.js and npm on every host of the Ubuntu and RedHat families.

    The shared prerequisite both npm examples await before their own logic. One
    ``run`` per family, driven by that family's deploy from :data:`PROVISIONERS`:
    the inventory is grouped by ``family`` first, so no host is contacted by a
    package manager it does not have, and an entry of an unknown family -- the
    Alpine host -- is left alone entirely. Returns nothing and prints nothing --
    it is a pure helper; the caller (an example's ``main`` or this module's) owns
    the output.

    Each ``run`` drives its deploy to completion over the real SSH transport and
    closes the hosts it opened. An unreachable host or a rejected sudo
    credential raises ``HostConnectionError`` / ``PrivilegeError``; a failed
    install raises ``CommandError`` naming the host and the package command. With
    no host of a family in the inventory that family's step is skipped.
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
        hosts = [entry["host"] for entry in inventory if entry.get("family") == family]
        if not hosts:
            continue
        provisioned = True
        print(f"== Provisioning npm on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        await provision_npm(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== npm ready (npm -v runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
