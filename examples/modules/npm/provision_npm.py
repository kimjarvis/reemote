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

On Ubuntu the runtime and the client are the question of which build the host
resolves. Ubuntu's own ``nodejs`` deb (noble/universe: ``18.19.1+dfsg``) ships
the ``node`` binary only -- the client is its own ``npm`` deb, which pulls the
``node-*`` chain behind it -- while the NodeSource ``nodejs`` deb the ``nodejs``
role installs owns ``/usr/bin/npm`` and declares ``Provides: npm``/
``Conflicts: npm``, so asking for Ubuntu's ``npm`` alongside that build is what
fails with ``E: Unable to correct problems, you have held broken packages``
(exit 100). Because a helper cannot know which build a host carries without
looking, the Ubuntu deploy installs the runtime and then *probes*: ``npm`` is
asked for, one elevated step at a time, only on the hosts where the probe found
no client. A NodeSource host therefore stops after the first request, and a host
handed Ubuntu's build -- the current demo host, whose NodeSource definition has
been removed -- gets the separate client deb that completes it.

Neither deploy configures a repository of its own: the examples only need *an*
npm, any version, and each host's existing sources resolve one. A deploy that
must pin a release would add an ``apt.repo``/``dnf.repo`` request for the
NodeSource definition before this step, exactly as that role's migration does,
and the npm operations in the sibling examples are unchanged by whichever build
is installed.

Both families are selected *before* a deploy runs, so no deploy carries a
``when`` guard: ``provision_npm`` groups the inventory by ``family`` and drives
only the matching deploy, so a host is contacted exactly once and by the manager
that exists on it (the client follow-up is a third pass over the subset that
lacks ``npm``). Elevation is the same on both -- ``apt``/``dnf`` write a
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
    Shell,
    apt,
    dnf,
    gather_action,
    op,
    run,
    validate_inventory,
)

# The Ubuntu package that puts ``node`` on the PATH. Whether that is enough for
# ``npm`` depends on which build the host resolves, so the client is not asked
# for here: the probe below decides. A module-level tuple, so the request kwargs
# stay hashable and identical in the prepare and apply phases.
UBUNTU_NPM_PACKAGES = ("nodejs",)

# Ubuntu's own client deb, for the hosts whose runtime build does not carry it.
# Heavy by design (it pulls the distro's ``node-*`` chain), but it is the only
# client available from Ubuntu's sources, and it is never sent to a host that
# already has an ``npm``.
UBUNTU_NPM_CLIENT_PACKAGES = ("npm",)

# The two Enterprise Linux RPMs for the same step, both from AppStream: there the
# client really is a separate package that co-installates with the runtime, so
# both names are asked for at once and no probe is needed.
REDHAT_NPM_PACKAGES = ("nodejs", "npm")

# Ask the host whether it already has an ``npm``. Run unprivileged through
# ``gather_action`` as an action (not a fact), and ``|| true`` so the probe
# reports "absent" as exit 0 with empty stdout rather than raising: a missing
# client is the condition being tested for, not a failure.
NPM_PROBE_COMMAND = "sh -c 'command -v npm || true'"


def install_nodejs_and_npm_apt(host: Host) -> Generator[OperationRequest]:
    """Install the Node.js runtime with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install nodejs``. The
    request names only the runtime because whether it also carries the client
    depends on the build the host resolves -- Ubuntu's own deb does not, the
    NodeSource one does -- and :func:`provision_npm` settles that with a probe
    rather than a guess.
    """
    yield op(
        apt.packages,
        name="Install nodejs",
        packages=UBUNTU_NPM_PACKAGES,
        sudo=True,
    )


def install_npm_client_apt(host: Host) -> Generator[OperationRequest]:
    """Add Ubuntu's separate ``npm`` deb to a host whose runtime lacks the client.

    The follow-up pass of the Ubuntu half, sent only to the entries the probe
    found without an ``npm``. ``apt.packages`` is idempotent again, so a host
    where the client arrived between the probe and this request plans no change;
    a NodeSource host is never in this deploy at all, which is what keeps the
    ``Conflicts: npm`` transaction from being attempted (see the module
    docstring).
    """
    yield op(
        apt.packages,
        name="Install npm",
        packages=UBUNTU_NPM_CLIENT_PACKAGES,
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
# ``nodejs`` packages, frozen into one request. ``"Alpine"`` has no entry: the npm
# examples skip that family, so nothing is installed on it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_nodejs_and_npm_apt,
    "RedHat": install_nodejs_and_npm_dnf,
}

# Families whose runtime install can leave the client missing, mapped to the
# deploy that completes them. Only the families listed here are probed: on
# Enterprise Linux the client is asked for beside the runtime in one
# transaction, so nothing is left to check there.
CLIENT_FOLLOWUPS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_npm_client_apt,
}


async def _entries_missing_npm(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the entries whose host has no ``npm`` on its PATH.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here. The probe
    answers between two deploys rather than inside one, which is why it may steer
    the second deploy at all: a request generator that branched on host state
    would raise ``DeterminismError``. Non-zero exits are not expected (the command
    ends in ``|| true``), and any stdout text counts as "the client is there".
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=NPM_PROBE_COMMAND)
    return [
        entry
        for entry in entries
        if not (results.get(entry["host"]) or {}).get("stdout", "").strip()
    ]


async def provision_npm(inventory: list[dict[str, Any]]) -> None:
    """Install Node.js and npm on every host of the Ubuntu and RedHat families.

    The shared prerequisite both npm examples await before their own logic. One
    ``run`` per family, driven by that family's deploy from :data:`PROVISIONERS`:
    the inventory is grouped by ``family`` first, so no host is contacted by a
    package manager it does not have, and an entry of an unknown family -- the
    Alpine host -- is left alone entirely. For each family listed in
    :data:`CLIENT_FOLLOWUPS` the installed hosts are then probed for ``npm`` and
    only the ones without it get the follow-up deploy, which is what lets the same
    helper serve a NodeSource build (probe hits, nothing sent) and Ubuntu's own
    build (probe misses, client deb installed). Returns nothing and prints
    nothing -- it is a pure helper; the caller (an example's ``main`` or this
    module's) owns the output.

    Each ``run`` drives its deploy to completion over the real SSH transport and
    closes the hosts it opened. An unreachable host or a rejected sudo
    credential raises ``HostConnectionError`` / ``PrivilegeError``; a failed
    install raises ``CommandError`` naming the host and the package command. With
    no host of a family in the inventory that family's step is skipped.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await run(entries, deploy)
        followup = CLIENT_FOLLOWUPS.get(family)
        if followup is None:
            continue
        missing = await _entries_missing_npm(entries)
        if missing:
            await run(missing, followup)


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
