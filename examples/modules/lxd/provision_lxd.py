# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the LXD snap on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
LXD is *not* set up out of the box -- on Ubuntu it ships as a snap rather than
a default install, and on Enterprise Linux it is snap-only (no ``lxd`` RPM
exists) -- so the reemote ``lxd`` module drives the ``lxc`` client the snap
provides rather than installing it.

The other example scripts in this directory assume LXD is already present on
their hosts and do not call this script to install it; they only import utility
functions such as :func:`inventory_parser` from here. Run this script
separately to provision the hosts before the examples, or deprovision them
afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions LXD;
``--present False`` (``-p False``, also accepted as ``-p=False``) uninstalls it
and returns the hosts to their previous state. This script is responsible only
for installing and uninstalling supporting software, not for undoing changes
made by the example scripts: each example removes the artifacts it creates.

Provisioning is the reemote equivalent of these shell commands::

    sudo snap install lxd --channel=6/stable       # Ubuntu and RedHat
    sudo lxd init --auto                           # Ubuntu and RedHat
    sudo dnf -y install epel-release               # RedHat only
    sudo dnf -y install snapd                      # RedHat only
    sudo systemctl enable --now snapd snapd.socket # RedHat only
    sudo ln -s /var/lib/snapd/snap /snap           # RedHat only
    sudo usermod -aG lxd <login user>              # Ubuntu and RedHat

Both families end up on the same LXD snap, so the ``lxd`` module's commands and
facts are family-invariant: ``install_lxd`` yields one ``snap.package`` request
(``packages=("lxd",)``, ``channel="6/stable"``, ``sudo=True``) for either of
them, driven by ``run`` over the default ``Host.from_inventory`` factory, so it
installs over the real SSH transport and is idempotent on the ``SnapPackage``
fact -- a host that already has lxd on the requested channel plans no change.
The channel is pinned to ``6/stable``, the series both demo families track: the
``latest/stable`` default would plan a ``snap refresh --channel=`` switch there,
mutating the shared hosts' tracking channel on every example run. The rendered
command is reemote's ``snap install lxd --channel=6/stable``.

RedHat needs three steps Ubuntu does not, because EPEL is the only source of
LXD there: no ``lxd`` RPM exists in the Enterprise Linux base repositories
(Canonical withdrew the package from EL), so the snap store itself has to be
set up first, and ``snapd`` lives in EPEL rather than the base set. A bare
EL9/EL10 host therefore has neither the repository nor the client, so
``install_snapd`` first yields a ``dnf.packages`` request for ``epel-release``
(the same two-step the ``ufw`` examples use) and only then one for ``snapd``,
which resolves once EPEL is enabled; the deploy is guarded ``when=is_redhat``
and both requests are idempotent on the installed-packages fact. Then
``SNAP_SETUP_COMMAND`` rides a ``Shell`` action and does the three things the
``snapd`` RPM leaves to the operator, each guarded so a re-run is a no-op: it
enables and starts ``snapd.service``/``snapd.socket`` (both ship disabled),
links ``/snap`` to ``/var/lib/snapd/snap``, and drops ``/usr/sbin/lxc``/
``/usr/sbin/lxd`` exec wrappers. The wrappers are what lets the examples keep
flagging ``sudo=True``: Enterprise Linux sudo has
``secure_path = /sbin:/bin:/usr/sbin:/usr/bin``, which carries ``/usr/bin/snap``
but not the snaps' own bin directory, so a bare ``sudo lxc`` would die with
``command not found``. Each wrapper ``exec``s the real
``/var/lib/snapd/snap/bin/<name>`` -- a symlink is not enough, because the snap
dispatcher keys on the invoked name. Ubuntu needs none of this: its snapd puts
``/snap/bin`` into sudo's ``secure_path`` itself.

``lxd init --auto`` and ``usermod -aG lxd`` have no operation counterpart --
reemote's ``lxd`` module manages instances, images, networks and storage, not
the daemon's own initialization, and the group database is not a module
namespace -- so both ride a ``Shell`` *action* through ``gather_action``.
Actions act immediately and cannot run inside a deploy (prepare must never
send, and the generator is re-invoked per phase), so ``provision_lxd`` awaits
each deploy barrier to completion first and only then fans the shell steps out.
``lxd init --auto`` is idempotent on the daemon's own state: upstream's
auto-init creates the ``default`` storage pool and the default profile's root
disk device only when no storage pool exists, and the ``lxdbr0`` bridge only
when no managed network or profile NIC exists -- an initialized daemon gets a
no-op apply and exit 0, so a host that already carries a configured LXD is
left untouched. The group step is ``sh -c 'usermod -aG lxd "$SUDO_USER"'``:
``$SUDO_USER`` is what sudo names the SSH login user with, so one command
serves every host, and ``-aG`` appends, making it a no-op where the user is
already a member. It is what the read-only fact gathers need -- they run
``lxc`` unprivileged and the daemon socket is group-readable -- and every
reemote run opens a fresh SSH session, which picks the new group up.

Deprovisioning reverses the provisioned stack in the opposite order::

    sudo sh -c 'gpasswd -d "$SUDO_USER" lxd'          # the group grant
    sudo snap remove lxd                              # both families' install
    sudo systemctl disable --now snapd snapd.socket   # RedHat bring-up
    sudo rm /snap /usr/sbin/lxc /usr/sbin/lxd         # RedHat side effects
    sudo dnf -y remove snapd epel-release             # RedHat packages

The teardown starts with the group un-grant -- same elevated ``sh -c`` carrier
as the grant so ``$SUDO_USER`` resolves to the same login user, but with
``gpasswd -d`` as the verb -- because the group itself disappears with the snap
and editing membership afterwards is meaningless. One ``snap.package`` request
with ``present=False`` then removes the snap; the initialized daemon's whole
state (pool, profile, ``lxdbr0``) lives under ``/var/snap/lxd`` and is the
snap's own payload, so the removal is also the ``lxd init`` reversal. Only then
does RedHat tear its snapd back down: the deploy stops and disables the two
units, the guarded cleanup action deletes the ``/snap`` symlink and the
``lxc``/``lxd`` PATH wrappers the bring-up wrote, and the final
``dnf.packages`` request removes the client and ``epel-release``. Ubuntu keeps
its base-image snapd.

The steps are scoped to :data:`SUPPORTED_FAMILIES` (``"Ubuntu"`` and
``"RedHat"``): both directions group the inventory by family before contacting
anything, so an Alpine host is never materialized or connected.
``install_lxd`` carries ``when=is_supported`` and ``install_snapd``
``when=is_redhat`` -- the same static guards the sibling examples use -- so both
deploys are safe to drive against a full inventory as well.

The module is both importable and a standalone program. Pass the inventory file
with ``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``),
for example::

    uv run python examples/modules/lxd/provision_lxd.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately not
``install.py`` or ``provision.py``: the flatpak and server example directories
already own those module names, and the offline example harness imports every
example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Generator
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
    dnf,
    gather_action,
    op,
    run,
    snap,
    systemd,
    validate_inventory,
)

# The families LXD reaches on the demo inventory. Enterprise Linux carries no
# lxd RPM, so the RedHat half installs it through the same snap as Ubuntu.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The snap that provides LXD itself. A module-level tuple, so the request
# kwargs stay hashable and identical in the prepare and apply phases.
LXD_PACKAGES = ("lxd",)

# The tracking channel to install on: the series both demo hosts already
# track, so provisioning plans no change there. The latest/stable default
# would plan a snap refresh --channel= switch on them.
LXD_CHANNEL = "6/stable"

# The EPEL repository-release package, enabled on Enterprise Linux before
# ``snapd`` so the store client resolves there on a bare EL9/EL10 host. A
# module-level tuple for the same hashability reason.
EPEL_PACKAGES = ("epel-release",)

# The EPEL package that provides the snap store client, and therefore LXD, on
# Enterprise Linux. A module-level tuple for the same hashability reason.
SNAPD_PACKAGES = ("snapd",)

# Where the snapd RPM puts its snaps' application binaries. Outside sudo's
# ``secure_path`` on Enterprise Linux, which is why the wrappers below exist.
SNAP_BIN_DIR = "/var/lib/snapd/snap/bin"

# Non-interactive daemon initialization: creates the default storage pool,
# the profile's root disk device and the lxdbr0 bridge -- each only when
# absent, so an initialized daemon is left untouched. Elevated, because
# configuring the daemon is root-owned.
INIT_COMMAND = "lxd init --auto"

# Adds the SSH login user to the ``lxd`` group the snap creates, so the
# examples' unprivileged fact reads may open the daemon socket. Carried by
# the elevated ``sh -c`` because the command runs under sudo, where
# ``$SUDO_USER`` is the login user; the outer quoting keeps the expansion
# inside the elevated shell rather than the remote login shell.
GROUP_COMMAND = """sh -c 'usermod -aG lxd "$SUDO_USER"'"""

# The RedHat-only snapd bring-up, in one elevated shell so a single round-trip
# does all three jobs and ``set -e`` reports the first failure. Each step is
# self-guarding, so a re-run sends nothing that changes the host. The command
# names absolute-path-free system tools (systemctl, ln, chmod), all of which
# sit inside sudo's ``secure_path``.
SNAP_SETUP_COMMAND = (
    "sh -c 'set -e; "
    "systemctl enable --now snapd snapd.socket; "
    "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap; "
    "for binary in lxc lxd; do "
    f'[ -x "/usr/sbin/$binary" ] || printf "%s\\n" "#!/bin/sh" '
    f'"exec {SNAP_BIN_DIR}/$binary \\"\\$@\\"" > "/usr/sbin/$binary"; '
    "chmod 755 \"/usr/sbin/$binary\"; "
    "done'"
)

# The reversal of GROUP_COMMAND: same elevated ``sh -c`` carrier so
# ``$SUDO_USER`` resolves to the same login user. The command is
# ``gpasswd -d`` rather than ``usermod -rG`` -- the form
# ``examples/modules/incus/provision_incus.py`` and ``examples/roles/docker.py``
# already use -- because shadow-utils only grew ``-r`` after 4.8.1: Ubuntu
# 22.04's ``usermod`` answers ``invalid option -- 'r'`` and exits 2, the same
# usage failure that is indistinguishable from "not a member". The guard is a
# membership test rather than a bare ``getent group lxd``: the reversal must
# answer exit 0 whenever there is nothing to undo -- ``$SUDO_USER`` empty (a
# direct root session), the ``lxd`` group already gone with a snap removed out
# from under this teardown, or the login user never added. ``id -nG`` lists the
# user's groups, so ``grep -qw lxd`` runs the un-grant only when the membership
# genuinely exists.
GROUP_UNSET_COMMAND = (
    "sh -c 'if [ -n \"$SUDO_USER\" ] && id -nG \"$SUDO_USER\" 2>/dev/null"
    " | grep -qw lxd; then gpasswd -d \"$SUDO_USER\" lxd; fi'"
)

# The RedHat bring-up's hand-made side effects, each guarded on existing: the
# /snap symlink and the two PATH wrappers. Not package payload, so the RPM
# removal leaves them; this action follows it.
SNAP_SIDE_EFFECTS_CLEANUP_COMMAND = (
    "sh -c 'if [ -L /snap ]; then rm /snap; fi; "
    "for binary in lxc lxd; do if [ -x \"/usr/sbin/$binary\" ]; then "
    "rm -f \"/usr/sbin/$binary\"; fi; done'"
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
    """Build the parser shared by the lxd examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same eligibility
    decision and the determinism guard holds.
    """
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    The same static read of ``host.family``. LXD reaches this family only
    through the EPEL ``snapd`` package, so it is the guard on
    :func:`install_snapd`.
    """
    return host.family == "RedHat"


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs LXD, i.e. is Ubuntu or RedHat.

    Composes the two single-family guards, so it still reads only static
    inventory data inside a stable module-level function. The Alpine demo
    host fails it, which is what keeps the snap out of a host that has no
    way to run LXD on it.
    """
    return is_ubuntu(host) or is_redhat(host)


def install_lxd(host: Host) -> Generator[OperationRequest]:
    """Install the lxd snap with ``snap.package`` -- both families' step.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``snap.package`` is idempotent on the
    ``SnapPackage`` fact: a host that already has lxd on the ``6/stable``
    channel plans no change. Installing writes system state, so the request
    is flagged ``sudo=True`` and the driver elevates the rendered
    ``snap install lxd --channel=6/stable``. On RedHat the snap client is
    already on ``/usr/bin/snap`` by then, which sudo's ``secure_path`` does
    carry, so the same command works on both families.
    """
    yield op(
        snap.package,
        name="Install lxd",
        packages=LXD_PACKAGES,
        channel=LXD_CHANNEL,
        sudo=True,
        when=is_supported,
    )


def install_snapd(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL and install the snap store client -- the RedHat step.

    The prerequisite ``lxd`` has no other source on Enterprise Linux: the
    ``lxd`` name resolves in no Enterprise Linux repository, EPEL included,
    while ``snapd`` resolves in EPEL. A bare EL9/EL10 host ships neither the
    repository nor the client, so this yields two ``dnf.packages`` requests in
    order -- ``epel-release`` first to enable the repository, then ``snapd``,
    which the now-enabled EPEL supplies. Each is branch-free and idempotent on
    the installed-packages fact, so a host that already carries both plans no
    change, and each transaction writes the root-owned rpm database, hence
    ``sudo=True``. The separate requests matter: the second ``dnf`` run reads
    the repository file the first installed.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install snapd",
        packages=SNAPD_PACKAGES,
        sudo=True,
        when=is_redhat,
    )


def remove_lxd_snap(host: Host) -> Generator[OperationRequest]:
    """Remove the lxd snap (fact-gated on SnapPackage)."""
    yield op(
        snap.package,
        name="Remove lxd",
        packages=LXD_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_snapd_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: stop+disable the units, then remove client and EPEL release."""
    yield op(
        systemd.service,
        name="Stop and disable snapd.socket",
        service="snapd.socket",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Stop and disable snapd",
        service="snapd",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Remove snapd and epel-release",
        packages=SNAPD_PACKAGES + EPEL_PACKAGES,
        present=False,
        sudo=True,
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    The non-operation steps share this shape. ``gather_action`` re-connects
    (each deploy closed its hosts) and closes them again when it finishes, so
    fresh ``Host`` objects are built here. An action's exit status is data, so
    a non-zero result is raised as a ``CommandError`` naming the host and the
    elevated command; an unreachable host or a rejected sudo credential still
    raises ``HostConnectionError`` / ``PrivilegeError`` from the fan-out
    itself.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"sudo {command}",
                result["exit_status"],
                result["stderr"],
            )


async def provision_lxd(inventory: list[dict[str, Any]]) -> None:
    """Provision the lxd snap + an initialized daemon on the supported hosts.

    The shared prerequisite for the lxd examples. Scoped to
    :data:`SUPPORTED_FAMILIES`: the inventory is split by family first, so no
    other demo host is materialized or contacted. Returns nothing and prints
    nothing -- it is a pure helper; the caller (an example's ``main`` or this
    module's) owns the output.

    Barriers, in order:

    1. RedHat only: ``run`` drives ``install_snapd`` (a ``dnf.packages``
       deploy) to completion, then ``_run_shell`` brings snapd up
       (:data:`SNAP_SETUP_COMMAND`).
    2. Both families: ``run`` drives ``install_lxd`` (a ``snap.package``
       deploy) to completion over the real SSH transport.
    3. Both families: ``_run_shell`` initializes the daemon
       (:data:`INIT_COMMAND`), then hands the login user the daemon socket
       (:data:`GROUP_COMMAND`).

    Each shell step runs only after the deploy barrier before it, because an
    action cannot run inside a deploy. With no supported host in the inventory
    this is a no-op. A non-zero shell exit is raised as a ``CommandError``
    naming the host; an unreachable host or a rejected sudo credential raises
    ``HostConnectionError`` / ``PrivilegeError`` from any step.
    """
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    targets = ubuntu + redhat
    if not targets:
        return

    # 1. RedHat only: the snap store client LXD arrives through, then the
    #    enable/symlink/wrapper bring-up the RPM leaves to the operator.
    if redhat:
        await run(redhat, install_snapd)
        await _run_shell(redhat, SNAP_SETUP_COMMAND)

    # 2. Both families: the lxd snap itself, one deploy across them.
    await run(targets, install_lxd)

    # 3. Both families: initialize the daemon, then give the login user the
    #    group the unprivileged fact reads need.
    await _run_shell(targets, INIT_COMMAND)
    await _run_shell(targets, GROUP_COMMAND)


async def deprovision_lxd(inventory: list[dict[str, Any]]) -> None:
    """Tear the LXD stack back down on the Ubuntu and RedHat hosts.

    The mirror of :func:`provision_lxd` in reverse: un-grant the group, remove
    the snap on both families, then the RedHat snapd reversal (units, packages,
    then the guarded side-effect action). Other families are never contacted.
    Same error contract: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a
    failing removal or shell.
    """
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    targets = ubuntu + redhat
    if not targets:
        return

    # 1. Both families: hand the login user back out of the daemon group while
    #    the group still exists.
    await _run_shell(targets, GROUP_UNSET_COMMAND)

    # 2. Both families: the snap itself, daemon state included.
    await run(targets, remove_lxd_snap)

    # 3. RedHat only: snapd units and packages, then the wrapper/symlink sweep.
    if redhat:
        await run(redhat, remove_snapd_dnf)
        await _run_shell(redhat, SNAP_SIDE_EFFECTS_CLEANUP_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether LXD should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} lxd on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_lxd(inventory)
        else:
            await deprovision_lxd(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== lxd snap installed and the daemon initialized ==")
    else:
        print("== lxd removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
