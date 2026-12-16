# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision flatpak on the Ubuntu and RedHat demo hosts.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/flatpak/``:
flatpak is *not* set up out of the box on either demo family -- Ubuntu ships
snap, not flatpak, and the Enterprise Linux image ships neither -- so the
examples assume flatpak and its ``flathub`` remote are already present and
would fail (or read as empty) on a host without them.

The other example scripts in this directory assume the supporting software is
already present on their hosts and do not call this script to install it; they
only import utility functions such as :func:`inventory_parser` and
:data:`SUPPORTED_FAMILIES` from here. Run this script separately to provision
the hosts before the examples, or deprovision them afterwards. Each example
undoes its own artifacts -- an installed application is uninstalled again --
while this script is responsible only for the supporting tool and remote, not
for undoing every change made by the example scripts.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions the
module's supporting software on the supported families; ``--present False``
(``-p False``, also accepted as ``-p=False``) removes the ``flathub`` remote
and uninstalls the tool again, returning the hosts to their previous state.

Provisioning is the reemote equivalent of three shell commands::

    sudo apt-get install -y flatpak           # Ubuntu
    sudo dnf install -y --allowerasing flatpak  # RedHat
    sudo flatpak remote-add --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo

The first two are one real operation per family: :data:`PROVISIONERS` maps
each inventory family to a deploy that yields that family's ``*.packages``
request (``packages=FLATPAK_PACKAGES``, ``sudo=True``), driven by ``run`` over
the default ``Host.from_inventory`` factory, so it installs over the real SSH
transport and is idempotent on that manager's installed-packages fact -- a
host that already has flatpak plans no change and sends nothing. The rendered
command is reemote's non-interactive ``apt-get -y ... install flatpak`` on
Ubuntu and ``dnf install -y --allowerasing flatpak`` on Enterprise Linux, where
the name resolves in CentOS Stream 9 AppStream (``flatpak 1.12.9``) with no
extra repository -- the same distro package rather than a
Flatpak-for-Enterprise-Linux add-on.

Only the RedHat half carries ``allowerasing``, because that EL9 closure is not
installable as a plain transaction: ``flatpak`` pulls the desktop portal and
pipewire stack, whose audio pieces arrive as *either* ``pulseaudio-daemon`` or
``pipewire-pulseaudio`` -- packages that declare each other conflicting -- so
dnf aborts with ``pulseaudio-daemon conflicts with
pipewire-pulseaudio-1.4.11-1.1.el9.x86_64`` (what the 8 December example
sweep hit on the CentOS Stream 9 demo host, issue #123 class 4).
``--allowerasing`` is dnf's own suggested remedy for that abort: it lets the
solver replace one side with the other instead of refusing the transaction.
Nothing else about the step changes -- the flag reshapes only the command, so
the request stays idempotent on the installed-packages fact and a converged
host still plans no change -- and the examples below only run ``flatpak`` and
``flatpak list``, never the audio stack the swap trades away.

The third has no operation counterpart -- reemote's ``flatpak`` module manages
applications, not remotes -- so it rides a ``Shell`` *action* through
``gather_action``. Actions act immediately and cannot run inside a deploy
(prepare must never send, and the generator is re-invoked per phase), so
:func:`provision_flatpak` awaits every ``*.packages`` deploy barrier to
completion first and only then fans the ``remote-add`` command out across both
families at once. ``--if-not-exists`` makes the remote add idempotent too: a
host that already carries ``flathub`` is left untouched. The command is
family-invariant, which is why one fan-out covers the Ubuntu and RedHat hosts
together. The action's exit status is data, so a non-zero result is raised as
a ``CommandError`` naming the host, while an unreachable host or a rejected
sudo credential still raises ``HostConnectionError`` / ``PrivilegeError``.

Both families are selected *before* a deploy runs, so neither package deploy
carries a ``when`` guard: :func:`provision_flatpak` groups the inventory by
``family`` and drives only the matching deploy, so a host is contacted exactly
once and by the manager that exists on it. Elevation is the same on both --
``apt``/``dnf`` write a root-owned package database that ``sudo`` reaches, and
unlike the Alpine hosts both demo families ship it.

Deprovisioning reverses the three commands in order. One elevated ``Shell``
action removes the system ``flathub`` remote first, guarded so a host without
flatpak or without that remote is a clean no-op; the remote is deleted while
the tool can still run it, before the package transaction removes the tool.
Then the inverse ``*.packages`` deploy (``present=False``, ``sudo=True``) runs
per family, idempotently leaving an absent package alone and removing only
``flatpak`` itself, not unrelated packages.

The ``"Alpine"`` family is deliberately absent from :data:`SUPPORTED_FAMILIES`
and :data:`PROVISIONERS`. The flatpak examples guard themselves to Ubuntu and
RedHat, so an Alpine entry is never asked to run a ``flatpak`` command and
needs no flatpak installed; the helper contacts no host of a family it does
not know.

The module is both importable (``from provision_flatpak import inventory_parser``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/flatpak/provision_flatpak.py --inventory inventory.json --present True
    uv run python examples/modules/flatpak/provision_flatpak.py --inventory inventory.json --present False

The basename is deliberately ``provision_flatpak.py`` rather than ``install.py``
or ``provision.py``: other example directories already own those module names,
and the offline example harness imports every example in one process, where a
reused basename would resolve ``from ... import`` against the wrong
directory's cached helper.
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
    Shell,
    apt,
    dnf,
    gather_action,
    op,
    run,
    validate_inventory,
)

# Families the flatpak examples cover; an inventory entry of any other family
# is left alone entirely, matching the examples' is_ubuntu_or_redhat guard.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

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

# The teardown counterpart, run while flatpak is still installed so it can
# remove the system remote. The ``2>/dev/null || true`` keeps a host that never
# had the tool or the remote a clean no-op; ``--force`` removes the remote even
# if applications still reference it.
REMOTE_DELETE_COMMAND = (
    f"sh -c 'flatpak remote-delete --system --force {FLATHUB_REMOTE} "
    ">/dev/null 2>&1 || true'"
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
    """Build the parser shared by the flatpak examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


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


def remove_flatpak_apt(host: Host) -> Generator[OperationRequest]:
    """Remove the flatpak tool with ``apt.packages`` -- the Ubuntu teardown.

    The exact inverse of :func:`install_flatpak_apt`: ``present=False`` removes
    only ``flatpak`` and is idempotent on an absent package.
    """
    yield op(
        apt.packages,
        name="Remove flatpak",
        packages=FLATPAK_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_flatpak_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the flatpak tool with ``dnf.packages`` -- the RedHat teardown.

    The exact inverse of :func:`install_flatpak_dnf`: ``present=False`` removes
    only ``flatpak`` and is idempotent on an absent package. Removal needs no
    ``allowerasing`` -- the conflicting audio pair is only part of the install
    closure.
    """
    yield op(
        dnf.packages,
        name="Remove flatpak",
        packages=FLATPAK_PACKAGES,
        present=False,
        sudo=True,
    )


# Each inventory family's provisioning and deprovisioning deploys -- its package
# manager, the same package name. ``"Alpine"`` has no entry: the flatpak
# examples skip that family, so nothing is installed on it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_flatpak_apt,
    "RedHat": install_flatpak_dnf,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_flatpak_apt,
    "RedHat": remove_flatpak_dnf,
}


async def _run_shell(
    entries: list[dict[str, Any]], command: str, *, sudo: bool = False
) -> None:
    """Fan one ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects and closes each host when it finishes. An
    action's exit status is data, so a non-zero result is raised as a
    ``CommandError`` naming the host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command, sudo=sudo)
    for name, result in results.items():
        if result["exit_status"] != 0:
            prefix = "sudo " if sudo else ""
            raise CommandError(
                name, f"{prefix}{command}", result["exit_status"], result["stderr"]
            )


async def provision_flatpak(inventory: list[dict[str, Any]]) -> None:
    """Provision flatpak + the flathub remote on the Ubuntu and RedHat hosts.

    The shared prerequisite every flatpak example assumes. Scoped to
    :data:`SUPPORTED_FAMILIES`: the inventory is grouped by ``family`` first,
    so no host is contacted by a package manager it does not have and entries
    of an unknown family -- the Alpine hosts -- are left alone entirely. Returns
    nothing and prints nothing -- it is a pure helper; this module's ``main``
    owns the output.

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
    targets = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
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
    await _run_shell(targets, REMOTE_ADD_COMMAND, sudo=True)


async def deprovision_flatpak(inventory: list[dict[str, Any]]) -> None:
    """Remove flatpak and the flathub remote from the Ubuntu and RedHat hosts.

    The mirror of :func:`provision_flatpak`; unknown families are left alone
    entirely. The elevated ``Shell`` action removes the system ``flathub``
    remote first, while flatpak is still installed and able to run, and is a
    clean no-op on a host without the tool or the remote. Then the inverse
    ``*.packages`` deploy (``present=False``) runs per family. Same error
    contract: ``HostConnectionError`` for an unreachable host and
    ``CommandError`` naming the host for a failing shell or package
    transaction. With no supported host in the inventory nothing is contacted.
    """
    targets = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not targets:
        return

    # 1. Remove the remote while flatpak can still run its command.
    await _run_shell(targets, REMOTE_DELETE_COMMAND, sudo=True)

    # 2. Remove the tool, one deploy per family.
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
        help="whether flatpak should be present (True) or absent (False)",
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
            "\n== No host in the 'Ubuntu' or 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} flatpak on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_flatpak(inventory)
        else:
            await deprovision_flatpak(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== flatpak installed and the flathub remote added ==")
    else:
        print("== flatpak removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
