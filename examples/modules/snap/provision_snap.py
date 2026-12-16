# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision snapd on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``snap`` module drives the ``snap`` client and deliberately does not
install it, and the module drops pyinfra's ``requires_command`` gating, so on a
host without the client every fact read answers an empty value rather than
raising (``SnapPackage`` reads ``None``, ``SnapPackages`` reads ``[]`` and
``SnapOptions`` reads ``{}``), while an elevated ``snap`` operation that runs
the client fails with ``command not found``. This script installs (or removes)
the client, so the examples demonstrate the real snap stores.

The other example scripts in this directory assume snapd is already present on
their hosts and do not call this script to install it; they only import utility
functions such as :func:`inventory_parser` and :data:`SUPPORTED_FAMILIES` from
here. Run this script separately to provision the hosts before the examples, or
deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions snapd
on the RedHat hosts; ``--present False`` (``-p False``, also accepted as
``-p=False``) removes only the packages, units, markers and symlink this helper
installed, leaving pre-existing packages and service state alone. This script
is responsible only for installing and uninstalling supporting software, not
for undoing changes made by the example scripts: each example removes the snaps
it installed and restores the snap options it changed.

Supported families are ``SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")``. Ubuntu is
the primary home of Canonical's snap ecosystem and ships ``snapd`` in its base
image; if a minimal Ubuntu image lacks it, the vendor installation method is
``sudo apt update && sudo apt install snapd``. The helper deliberately has no
Ubuntu entry, because the demo Ubuntu hosts boot with the client, the service
and the socket already in place, and deprovisioning must not purge base-image
software the provisioner never installed. Enterprise Linux (RHEL, CentOS
Stream, AlmaLinux) is supported via EPEL -- snapd is packaged there rather than
in the base repositories, which makes snap less common than native ``dnf``/``rpm``
packages or containers on that family. Alpine Linux is not supported at all:
snapd requires systemd and glibc whereas Alpine uses OpenRC and musl, so hosts
in that family are skipped outright and never contacted.

Provisioning on RedHat is the reemote equivalent of the vendor instructions::

    sudo dnf install epel-release
    sudo dnf install snapd
    sudo systemctl enable --now snapd.socket
    sudo ln -s /var/lib/snapd/snap /snap

A ``DnfPackages`` preflight records per RedHat host which packages are missing:
EPEL counts as present when any installed package name starts with
``epel-release`` (AlmaLinux 10 altarch preinstalls
``epel-release-almalinux-altarch``), and ``snapd`` only when a package named
``snapd`` is installed. For each missing package the deploy records ownership
with a marker file through ``files.install``
(``/var/lib/reemote-snap-epel`` or ``/var/lib/reemote-snap-snapd``) immediately
before installing it with an idempotent ``dnf.packages`` request
(``epel-release`` before ``snapd``, each ``sudo=True``, so the second
transaction reads the repository file the first installed). Writing the marker
first means a failed marker write never starts the package install, while an
install that fails or is interrupted after its marker is written remains owned
by this helper for deprovisioning. A host that already carried either package
has no marker written for it and is left to its existing installation and
state. The RPM leaves ``snapd.service``/``snapd.socket`` disabled and ``/snap``
unlinked, so after the deploy barrier one elevated ``Shell`` action runs
:data:`SNAP_SETUP_COMMAND` only on hosts where this helper installed ``snapd``:
``systemctl enable --now snapd snapd.socket`` plus a guarded
``ln -s /var/lib/snapd/snap /snap`` that leaves an existing link alone. A host
that already carried ``snapd`` keeps its existing unit state and symlink. The
action cannot run inside the deploy (prepare must never send), so it runs after
the deploy completes on freshly built hosts.

Deprovisioning reverses only what this helper installed. A ``File`` preflight
reads both marker paths for each RedHat host. Only a host carrying the snapd
marker gets the ``systemd.service`` requests stopping and disabling
``snapd.socket`` and ``snapd``, the ``dnf.packages(present=False)`` removal of
``snapd`` and its marker, and after the deploy barrier the guarded elevated
shell removal of the ``/snap`` symlink (:data:`SNAP_LINK_CLEANUP_COMMAND`);
that symlink is not RPM payload, so removing it is likewise limited to marked
hosts. Only a host carrying the EPEL marker gets ``epel-release`` and its
marker removed. A host that already carried ``snapd`` keeps its existing
package, unit state and symlink, and a host that already carried
``epel-release`` keeps that package; both directions are idempotent, and
Ubuntu and Alpine entries are never contacted.

The module is both importable (``from provision_snap import provision_snap`` or
``deprovision_snap``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``), for
example::

    uv run python examples/modules/snap/provision_snap.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_snap.py`` rather than ``install.py`` or ``provision.py``: the
flatpak, server, gem, lxd, go, cargo, npm and mysql example directories already
own those module names, and the offline example harness imports every example in
one process, where a reused basename would resolve ``from ... import`` against
the wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Generator, Iterable
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    DnfPackages,
    File,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    dnf,
    files,
    gather_action,
    gather_fact,
    op,
    run,
    systemd,
    validate_inventory,
)

# Families the snap examples cover; an inventory entry of any other family is
# left alone entirely. See the module docstring for why Alpine is excluded.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The EPEL repository-release package, enabled on Enterprise Linux before
# ``snapd`` so the client resolves there on a bare EL9/EL10 host. A module-level
# tuple, so the request kwargs stay hashable and identical across deploy phases.
EPEL_PACKAGES = ("epel-release",)

# The EPEL package that puts the ``snap`` client the whole module drives on the
# PATH. A module-level tuple, so the request kwargs stay hashable and identical
# in the prepare and apply phases.
SNAPD_PACKAGES = ("snapd",)

# The bring-up the snapd RPM leaves to the operator, in one elevated shell so a
# single round-trip does both jobs and ``set -e`` reports the first failure. The
# units ship disabled and ``/snap`` is not linked by the package; each step is
# self-guarding, so a re-run changes nothing. systemctl and ln are system tools
# inside sudo's ``secure_path``.
SNAP_SETUP_COMMAND = (
    "sh -c 'set -e; "
    "systemctl enable --now snapd snapd.socket; "
    "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap'"
)

# Marker files dropped when this helper installed a package itself, so
# deprovisioning removes only what it added and preserves pre-existing EPEL or
# snapd installations.
EPEL_STATE_PATH = "/var/lib/reemote-snap-epel"
EPEL_STATE_CONTENT = "epel-release is managed by provision_snap\n"
SNAPD_STATE_PATH = "/var/lib/reemote-snap-snapd"
SNAPD_STATE_CONTENT = "snapd is managed by provision_snap\n"

# Per-host preflight maps filled by :func:`provision_snap` and
# :func:`deprovision_snap`; the deploys read only these static snapshots so
# their prepare and apply phases agree. Offline they are empty.
EPEL_WAS_MISSING: dict[str, bool] = {}
SNAPD_WAS_MISSING: dict[str, bool] = {}
EPEL_MARKER_PRESENT: dict[str, bool] = {}
SNAPD_MARKER_PRESENT: dict[str, bool] = {}

# The bring-up's ``ln -s /var/lib/snapd/snap /snap`` side effect, guarded on the
# symlink existing so a host that never ran it answers exit 0 having changed
# nothing. ``rm`` (not ``rm -rf``): the test proves it is a link, and removing
# a link must never recurse into the directory it points at.
SNAP_LINK_CLEANUP_COMMAND = "sh -c 'if [ -L /snap ]; then rm /snap; fi'"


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
    """Build the parser shared by the snap examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def epel_release_installed(package_names: Iterable[str]) -> bool:
    """Whether an installed package name identifies an EPEL release package.

    Standard RedHat hosts install ``epel-release``, while AlmaLinux 10 altarch
    preinstalls ``epel-release-almalinux-altarch`` (which provides the bare
    ``epel-release`` capability). Match the release-package prefix rather than
    the exact name so both forms count as EPEL.
    """
    return any(name.startswith("epel-release") for name in package_names)


def install_snapd_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL and install the snap client, recording ownership first.

    The ``snapd`` RPM lives in EPEL, which a bare EL9/EL10 host does not enable
    out of the box, so ``epel-release`` is installed before ``snapd`` when both
    are missing, letting the second ``dnf`` transaction read the repository
    file the first added. Each missing package is recorded with a marker file
    under ``/var/lib`` before its package install, so a failed marker write
    never starts the install and a failed or interrupted install remains owned
    by this helper for deprovisioning. The preflight maps default to true when
    no entry was captured so the deploy still builds its complete request set
    offline. Every request writes root-owned state, hence ``sudo=True``.
    """
    if EPEL_WAS_MISSING.get(host.name, True):
        yield op(
            files.install,
            name="Record ownership of the EPEL repository",
            content=EPEL_STATE_CONTENT,
            dest=EPEL_STATE_PATH,
            mode="0644",
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Install EPEL repository",
            packages=EPEL_PACKAGES,
            sudo=True,
        )
    if SNAPD_WAS_MISSING.get(host.name, True):
        yield op(
            files.install,
            name="Record ownership of the snapd package",
            content=SNAPD_STATE_CONTENT,
            dest=SNAPD_STATE_PATH,
            mode="0644",
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Install snapd",
            packages=SNAPD_PACKAGES,
            sudo=True,
        )


def remove_snapd_dnf(host: Host) -> Generator[OperationRequest]:
    """Stop+disable snapd and remove only the RPMs this helper installed.

    The marker preflight decides the scope per host: a host with the snapd
    marker gets fact-gated ``systemd.service`` requests stopping and disabling
    ``snapd.socket`` and ``snapd``, the ``dnf.packages(present=False)`` removal
    of ``snapd``, and its marker removed; a host with the EPEL marker gets
    ``epel-release`` and its marker removed. A host without the corresponding
    marker is left alone entirely, so pre-existing packages and unit state
    survive deprovisioning. Every request writes root-owned state, hence
    ``sudo=True``.
    """
    if SNAPD_MARKER_PRESENT.get(host.name, False):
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
            name="Remove snapd",
            packages=SNAPD_PACKAGES,
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove the snapd provisioning marker",
            path=SNAPD_STATE_PATH,
            present=False,
            sudo=True,
        )
    if EPEL_MARKER_PRESENT.get(host.name, False):
        yield op(
            dnf.packages,
            name="Remove the provisioning-installed EPEL repository",
            packages=EPEL_PACKAGES,
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove the EPEL provisioning marker",
            path=EPEL_STATE_PATH,
            present=False,
            sudo=True,
        )


# Each inventory family's provisioning deploy. Only RedHat needs one: Ubuntu
# ships snapd in its base image (see the module docstring), and the snap
# examples skip the Alpine family outright, where snap is not packaged.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": install_snapd_dnf,
}

# Only RedHat was provisioned; the table keys match PROVISIONERS exactly.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": remove_snapd_dnf,
}


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects and closes each host when it finishes. An
    action's exit status is data, so a non-zero result is raised as a
    ``CommandError`` naming the host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command, sudo=True)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, f"sudo {command}", result["exit_status"], result["stderr"]
            )


async def _gather_markers(
    redhat_entries: list[dict[str, Any]],
) -> tuple[dict[str, bool], dict[str, bool]]:
    """Read both provisioning marker paths for the RedHat hosts."""
    hosts = [Host.from_inventory(entry) for entry in redhat_entries]
    try:
        epel_markers = await gather_fact(hosts, File, EPEL_STATE_PATH)
        snapd_markers = await gather_fact(hosts, File, SNAPD_STATE_PATH)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return (
        {
            entry["host"]: isinstance(epel_markers.get(entry["host"]), dict)
            for entry in redhat_entries
        },
        {
            entry["host"]: isinstance(snapd_markers.get(entry["host"]), dict)
            for entry in redhat_entries
        },
    )


async def provision_snap(inventory: list[dict[str, Any]]) -> None:
    """Install and start snapd on every RedHat host that lacks it.

    A ``DnfPackages`` preflight on the RedHat hosts records which of them lack
    an ``epel-release*`` package and which lack ``snapd``, so the deploy
    installs and records ownership only for packages this helper actually adds.
    One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`, is followed by the elevated shell bring-up only for
    hosts where this helper installed ``snapd``: a host that already carried
    ``snapd`` keeps its existing package, unit state and ``/snap`` symlink. The
    inventory is grouped by ``family`` first, so no host is contacted by a
    provisioning step it does not need -- Ubuntu and Alpine entries are left
    alone entirely. Returns nothing and prints nothing -- it is a pure helper;
    the caller owns the output.

    Both barriers run in order over the same RedHat group: the ``dnf.packages``
    deploy, then the ``Shell`` action over the subset whose ``snapd`` this
    helper installed. The action runs only after the deploy barrier, because
    an action cannot run inside a deploy, and it re-connects (the deploy closed
    its hosts) with freshly built ones it closes again.

    A non-zero shell exit is raised as a ``CommandError`` naming the host; an
    unreachable host or a rejected sudo credential raises ``HostConnectionError``
    / ``PrivilegeError`` from either step. With no RedHat host in the inventory
    this is a no-op.
    """
    redhat_entries = [
        entry for entry in inventory if entry.get("family") == "RedHat"
    ]
    if redhat_entries:
        hosts = [Host.from_inventory(entry) for entry in redhat_entries]
        try:
            packages = await gather_fact(hosts, DnfPackages)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in redhat_entries:
            installed = {
                package["name"]
                for package in packages.get(entry["host"]) or []
            }
            EPEL_WAS_MISSING[entry["host"]] = not epel_release_installed(installed)
            SNAPD_WAS_MISSING[entry["host"]] = "snapd" not in installed

    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        # 1. Install the client. ``run`` owns and closes the hosts it builds.
        await run(entries, deploy)
        # 2. Bring it up only where this helper installed snapd; a host that
        # already carried snapd keeps its existing units and symlink.
        to_setup = [
            entry
            for entry in entries
            if SNAPD_WAS_MISSING.get(entry["host"], True)
        ]
        if to_setup:
            await _run_shell(to_setup, SNAP_SETUP_COMMAND)


async def deprovision_snap(inventory: list[dict[str, Any]]) -> None:
    """Remove and clean up only what this helper provisioned on RedHat hosts.

    The mirror of :func:`provision_snap`: a marker-file preflight records which
    RedHat hosts carry this helper's EPEL and snapd markers, then each
    supported family's deploy from :data:`DEPROVISIONERS` runs, followed by the
    guarded ``/snap`` symlink cleanup only over hosts marked as
    provisioning-installed snapd. Entries of any other family are left alone
    entirely, so Ubuntu and Alpine hosts are never contacted. Pre-existing
    packages and unit state are untouched, and every request is fact-gated or
    marker-gated, so a host that never provisioned (or a second run) plans no
    change. Same error contract: ``CommandError`` / ``HostConnectionError`` /
    ``PrivilegeError``.
    """
    redhat_entries = [
        entry for entry in inventory if entry.get("family") == "RedHat"
    ]
    if redhat_entries:
        epel_markers, snapd_markers = await _gather_markers(redhat_entries)
        EPEL_MARKER_PRESENT.update(epel_markers)
        SNAPD_MARKER_PRESENT.update(snapd_markers)

    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await run(entries, deploy)
        marked = [
            entry
            for entry in entries
            if SNAPD_MARKER_PRESENT.get(entry["host"], False)
        ]
        if marked:
            await _run_shell(marked, SNAP_LINK_CLEANUP_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether snapd should be present (True) or absent (False)",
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

    action = "provision" if args.present else "deprovision"
    handlers = PROVISIONERS if args.present else DEPROVISIONERS
    hosts = [
        entry["host"] for entry in inventory if entry.get("family") in handlers
    ]
    if not hosts:
        handled = ", ".join(f"'{family}'" for family in handlers)
        print(
            f"\n== No host in a family this helper can {action} ({handled}); "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} snapd on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_snap(inventory)
        else:
            await deprovision_snap(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== snap ready (sudo snap list runs on the host) ==")
    else:
        print(
            "== snapd deprovisioning complete (only packages and markers "
            "this helper installed were removed) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
