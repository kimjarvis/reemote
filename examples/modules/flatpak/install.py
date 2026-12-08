# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision flatpak on the Ubuntu and RedHat demo hosts before the flatpak examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for ``flatpak_packages.py`` and ``flatpak_flatpak_package.py``:
flatpak is *not* set up out of the box on either demo family -- Ubuntu ships snap,
not flatpak, and the Enterprise Linux image ships neither -- so both examples
await ``provision_flatpak`` from this module before they read or mutate any
flatpak state, and run even on a host where flatpak was never installed.

Provisioning is the reemote equivalent of three shell commands::

    sudo apt-get install -y flatpak           # Ubuntu
    sudo dnf install -y --allowerasing flatpak  # RedHat
    sudo flatpak remote-add --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo

The first two are one real operation per family: :data:`PROVISIONERS` maps each
inventory family to a deploy that yields that family's ``*.packages`` request
(``packages=FLATPAK_PACKAGES``, ``sudo=True``), driven by ``run`` over the
default ``Host.from_inventory`` factory, so it installs over the real SSH
transport and is idempotent on that manager's installed-packages fact -- a host
that already has flatpak plans no change and sends nothing. The rendered command
is reemote's non-interactive ``apt-get -y ... install flatpak`` on Ubuntu and
``dnf install -y --allowerasing flatpak`` on Enterprise Linux, where the name
resolves in CentOS Stream 9 AppStream (``flatpak 1.12.9``) with no extra
repository -- the same distro package rather than a Flatpak-for-Enterprise-Linux
add-on.

Only the RedHat half carries ``allowerasing``, because that EL9 closure is not
installable as a plain transaction: ``flatpak`` pulls the desktop portal and
pipewire stack, whose audio pieces arrive as *either* ``pulseaudio-daemon`` or
``pipewire-pulseaudio`` -- packages that declare each other conflicting -- so
dnf aborts with ``pulseaudio-daemon conflicts with
pipewire-pulseaudio-1.4.11-1.1.el9.x86_64`` (what the 8 December example sweep
hit on the CentOS Stream 9 demo host, issue #123 class 4). ``--allowerasing`` is
dnf's own suggested remedy for that abort: it lets the solver replace one side
with the other instead of refusing the transaction. Nothing else about the step
changes -- the flag reshapes only the command, so the request stays idempotent on
the installed-packages fact and a converged host still plans no change -- and the
examples below only run ``flatpak`` and ``flatpak list``, never the audio stack
the swap trades away.

The third has no operation counterpart -- reemote's ``flatpak`` module manages
applications, not remotes -- so it rides a ``Shell`` *action* through
``gather_action``. Actions act immediately and cannot run inside a deploy
(prepare must never send, and the generator is re-invoked per phase), so
``provision_flatpak`` awaits every ``*.packages`` deploy barrier to completion
first and only then fans the ``remote-add`` command out across both families at
once. ``--if-not-exists`` makes the
remote add idempotent too: a host that already carries ``flathub`` is left
untouched. The command is family-invariant, which is why one fan-out covers the
Ubuntu and RedHat hosts together. The action's exit status is data, so a
non-zero result is raised as a ``CommandError`` naming the host, while an
unreachable host or a rejected sudo credential still raises
``HostConnectionError`` / ``PrivilegeError``.

Both families are selected *before* a deploy runs, so neither package deploy
carries a ``when`` guard: ``provision_flatpak`` groups the inventory by
``family`` and drives only the matching deploy, so a host is contacted exactly
once and by the manager that exists on it. Elevation is the same on both --
``apt``/``dnf`` write a root-owned package database that ``sudo`` reaches, and
unlike the Alpine host both demo families ship it.

The ``"Alpine"`` family is deliberately absent from :data:`PROVISIONERS`. The
flatpak examples guard themselves to Ubuntu and RedHat, so an Alpine entry is
never asked to run a ``flatpak`` command and needs no flatpak installed; the
helper contacts no host of a family it does not know.

The module is importable (``from install import provision_flatpak``) and also
runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/flatpak/install.py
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

# The package that provides the flatpak tool itself, under the same name on both
# demo families (the Ubuntu deb and the Enterprise Linux RPM). A module-level
# tuple, so the request kwargs stay hashable and identical in the prepare and
# apply phases.
FLATPAK_PACKAGES = ("flatpak",)

# The remote the flatpak examples resolve their application IDs against, and
# the URL ``flatpak remote-add`` fetches its configuration from.
FLATHUB_REMOTE = "flathub"
FLATHUB_URL = "https://flathub.org/repo/flathub.flatpakrepo"

# ``--if-not-exists`` keeps the add idempotent: a host that already carries the
# remote is left untouched. Elevated, because a system remote is root-owned.
REMOTE_ADD_COMMAND = f"flatpak remote-add --if-not-exists {FLATHUB_REMOTE} {FLATHUB_URL}"



def install_flatpak_apt(host: Host) -> Generator[OperationRequest]:
    """Install the flatpak tool with ``apt.packages`` -- the Ubuntu step.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has flatpak plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install flatpak``.
    """
    yield op(
        apt.packages,
        name="Install flatpak",
        packages=FLATPAK_PACKAGES,
        sudo=True,
    )


def install_flatpak_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the flatpak tool with ``dnf.packages`` -- the RedHat step.

    The Enterprise Linux half of the same step: the ``flatpak`` name resolves in
    CentOS Stream 9 AppStream, so no repository request precedes it and the
    deploy stays branch-free like its apt twin. ``dnf.packages`` is idempotent
    on the installed-packages fact, so a host with flatpak plans no change, and
    the transaction writes the root-owned rpm database, hence ``sudo=True``.

    ``allowerasing=True`` is the EL9 part of the step: the closure pulls both
    ``pulseaudio-daemon`` and ``pipewire-pulseaudio``, which conflict, and dnf
    refuses the transaction unless it may replace one with the other (issue #123
    class 4). The flag reshapes only the rendered ``dnf install -y --allowerasing
    flatpak`` -- never the presence decision, and never the Ubuntu half, whose
    deb has no such closure.
    """
    yield op(
        dnf.packages,
        name="Install flatpak",
        packages=FLATPAK_PACKAGES,
        allowerasing=True,
        sudo=True,
    )


# Each inventory family's provisioning deploy -- its package manager, the same
# package name. ``"Alpine"`` has no entry: the flatpak examples skip that
# family, so nothing is installed on it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_flatpak_apt,
    "RedHat": install_flatpak_dnf,
}


async def provision_flatpak(inventory: list[dict[str, Any]]) -> None:
    """Provision flatpak + the flathub remote on the Ubuntu and RedHat hosts.

    The shared prerequisite both flatpak examples await before their own logic.
    Scoped to :data:`PROVISIONERS`: the inventory is grouped by ``family``
    first, so no host is contacted by a package manager it does not have and an
    entry of an unknown family -- the Alpine host -- is left alone entirely.
    Returns nothing and prints nothing -- it is a pure helper; the caller (an
    example's ``main`` or this module's) owns the output.

    Two barriers, in order:

    1. one ``run`` per family, driving that family's ``*.packages`` deploy from
       :data:`PROVISIONERS` to completion over the real SSH transport and
       closing the hosts it materializes;
    2. ``gather_action`` fans the ``Shell`` remote-add out across freshly built
       hosts of both families and closes them when it finishes. It runs only
       after the deploy barriers, because an action cannot run inside a deploy.

    A non-zero remote-add exit is raised as a ``CommandError`` naming the host
    (the action's exit status is otherwise data); an unreachable host or a
    rejected sudo credential raises ``HostConnectionError`` / ``PrivilegeError``
    from either step. With no host of a known family in the inventory this is a
    no-op.
    """
    targets = [entry for entry in inventory if entry.get("family") in PROVISIONERS]
    if not targets:
        return

    # 1. Install the tool, one deploy per family. ``run`` owns and closes the
    #    hosts it materializes.
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)

    # 2. Add the remote. ``gather_action`` re-connects (the deploys closed their
    #    hosts) and closes them again when it finishes, so build fresh ones.
    hosts = [Host.from_inventory(entry) for entry in targets]
    results = await gather_action(hosts, Shell, command=REMOTE_ADD_COMMAND, sudo=True)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"sudo {REMOTE_ADD_COMMAND}",
                result["exit_status"],
                result["stderr"],
            )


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
        print(f"== Provisioning flatpak on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return
    try:
        await provision_flatpak(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== flatpak installed and the flathub remote added ==")


if __name__ == "__main__":
    asyncio.run(main())