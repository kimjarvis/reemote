# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Ruff (and the uv it installs through) on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``ruff`` module drives the ``ruff`` command line (``ruff check``,
``ruff format``, ``ruff --version``, ...) and, for ``ruff.installed``, an
installer such as ``uv`` -- but it never installs either tool itself. Because
every fact command is bare ``ruff ...`` (or a ``command -v ruff`` probe), a host
without the binary exits 127 and the gather or operation raises
``CommandNotFoundError``. The demo hosts do not carry the pinned Ruff release
through apt or dnf, and the helper pins one version across every family through
``uv`` (Alpine's community ``apk`` exists but can lag), so it first makes
``uv`` available and then installs Ruff with it, so the examples demonstrate the
real ``ruff check``/``ruff format`` reading and the ``uv tool install ruff``
path.

The other example scripts in this directory assume Ruff is already present on
their hosts and do not call this script to install it; they only import utility
functions such as :func:`inventory_parser` from here. Run this script separately
to provision the hosts before the examples, or deprovision them afterwards.

Recommended installation per OS family (the official channels, for reference;
this helper pins one version across the fleet through uv):

* **Ubuntu** -- Astral's standalone installer
  (``curl -LsSf https://astral.sh/ruff/install.sh | sh``) or ``uv`` / ``pipx`` /
  ``pip``; Ubuntu publishes no official apt repository for Ruff, and snap or a
  third-party apt repository are alternatives.
* **RedHat** (RHEL / AlmaLinux / Rocky / CentOS Stream) -- Astral's standalone
  installer or ``uv`` / ``pipx`` / ``pip``; there is no official dnf/yum Ruff
  package, and snap is an alternative where snapd is enabled.
* **Alpine** -- ``apk add ruff`` from the ``community`` repository (musl
  target), or the standalone installer / ``uv`` / ``pipx`` / ``pip`` for the
  latest upstream release.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions uv
and Ruff; ``--present False`` (``-p False``, also accepted as ``-p=False``)
uninstalls both and returns the hosts to their previous state. Provisioning is
the reemote equivalent of these shell commands::

    sudo snap install astral-uv --classic    # Ubuntu, RedHat (with snapd bring-up)
    doas apk add uv                          # Alpine
    uv tool install ruff==0.17.2             # every family, unprivileged

with a snapd bring-up ahead of the snap on Enterprise Linux (a bare EL9/EL10
host ships no snap client, so EPEL's ``snapd`` RPM is installed and the units
enabled first). Each step is a real,
idempotent operation: the uv snaps/apk and ``ruff.installed`` all report no
change on a host that already carries the tool, so a converged host sends
nothing.

Ruff is installed *unprivileged* through :func:`install_ruff`, which yields
``ruff.installed(version=RUFF_VERSION, installer="uv")`` -- ``uv tool`` puts the
``ruff`` executable in the connecting user's ``~/.local/bin``. That directory is
on the login PATH of the RedHat hosts but not on the non-login PATH an SSH exec
command sees on the Ubuntu and Alpine demo hosts, where a bare ``ruff check``
would otherwise still exit 127 after a successful install; :func:`_link_ruff_on_path`
makes the binary resolve system-wide with one guarded symlink per family. The
uv installs, by contrast, are root jobs (the snap writes root-owned system
state; the apk needs the escalator), which is why provisioning runs first, as
the examples' own deploy would if it managed the tool.

The three uv deploys carry no ``when`` guard -- the family is selected *before*
the deploy runs, because each half needs its own package manager and its own
escalator (the Alpine host has no ``sudo``). ``provision_ruff`` groups the
inventory by ``family``, brings snapd up on RedHat, installs uv per family, and
then runs the ruff install over every host it provisioned. An unknown family is
left alone entirely, so a bare-ruff request is never sent to a host with no uv.

Deprovisioning reverses only the supporting-software installation::

    uv tool uninstall ruff                    # while uv and the symlink still resolve
    rm -f /usr/local/bin/ruff                 # the provisioner's PATH symlink
    rm -rf ~/.local/share/uv ~/.cache/uv ~/.config/uv
    sudo snap remove astral-uv                # Ubuntu and RedHat
    sudo systemctl disable --now snapd snapd.socket && sudo rm /snap /usr/sbin/uv
    sudo dnf -y remove snapd epel-release     # RedHat only
    doas apk delete uv                        # Alpine

The unprivileged ``ruff.installed(present=False)`` request runs *before* the
PATH symlink is removed: on Ubuntu and Alpine ``command -v ruff`` only resolves
through that symlink, so unlinking first would make the fact see no Ruff and
skip the ``uv tool uninstall``. After the symlink and uv user data are cleaned
up, each family's uv carrier is removed -- Ubuntu's image-owned snapd stays,
while RedHat's snapd/epel-release, the snapd units and the guarded
``/usr/sbin/uv`` wrapper and ``/snap`` symlink are reverted -- and Alpine's
``uv`` apk is deleted. Every step is guarded so deprovisioning an already clean
host is a no-op.

The module is both importable (``from provision_ruff import provision_ruff``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/ruff/provision_ruff.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_ruff`` rather than ``provision.py``: the server example directory
owns that module name, and the offline example harness imports every example in
one process, where a reused basename would resolve ``from ... import`` against
the wrong directory's cached helper. The helper is self-contained (it does not
import another example directory's provisioning helper) for the same reason:
the harness re-imports each example with only its own directory on
``sys.path``, so a cross-directory helper import would not resolve.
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
    apk,
    dnf,
    gather_action,
    op,
    ruff,
    run,
    snap,
    systemd,
    validate_inventory,
)

# The pinned Ruff the examples operate on. ``ruff.installed`` is idempotent on the
# installed-ruff version fact, so a host already carrying this release sends no
# install command. Module-level so the request kwargs stay hashable and identical
# across the prepare and apply phases.
RUFF_VERSION = "0.17.2"

# Families the ruff examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The one Snap Store publication that puts ``uv`` on the PATH on both
# snap-equipped families (Astral ships it as ``astral-uv``, classic confinement).
UV_SNAPS = ("astral-uv",)

# The Alpine community apk that owns ``/usr/bin/uv``.
UV_PACKAGES = ("uv",)

# The EPEL repository-release package and the ``snapd`` client it supplies,
# installed on Enterprise Linux before the uv snap.
EPEL_PACKAGES = ("epel-release",)
SNAPD_PACKAGES = ("snapd",)

# Where the snapd RPM puts its snaps' application binaries -- outside sudo's
# ``secure_path`` on Enterprise Linux, which is why the ``uv`` wrapper exists.
SNAP_BIN_DIR = "/var/lib/snapd/snap/bin"

# The system-PATH visibility step, per family escalator (``sudo`` on Ubuntu and
# RedHat, passwordless ``doas -n`` on Alpine, which ships no sudo). Written as
# one *unprivileged* shell line that embeds its own escalation: the ``command
# -v`` guard makes the whole step a no-op where the bare command already
# resolves (the RedHat login PATH carries ``~/.local/bin``; a converged host
# carries the link), and expanding ``$HOME`` in the invoking, unprivileged
# shell before ``sudo``/``doas`` runs ``ln`` keeps the link target the
# connecting user's uv tool bin rather than root's.
PATH_LINK_COMMANDS = {
    family: (
        "command -v ruff >/dev/null 2>&1 || "
        f"{esc} ln -sf \"$HOME/.local/share/uv/tools/ruff/bin/ruff\" /usr/local/bin/ruff"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}

# The reversal of PATH_LINK_COMMANDS, spelled per family the same way (the guard
# runs unprivileged, only the ``rm`` self-elevates). Only a symlink that still
# points into a uv tool bin is removed, so a link the host owned before
# provisioning -- or a distro package owning the path -- survives.
PATH_LINK_CLEANUP_COMMANDS = {
    family: (
        "t=$(readlink /usr/local/bin/ruff 2>/dev/null || true); "
        'case "$t" in */uv/tools/ruff/bin/ruff) ' f"{esc} rm -f /usr/local/bin/ruff ;; esac"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}

# The unprivileged uv user-data teardown after the tool and its PATH link are
# gone: remove any leftover ruff binary link, the uv tool/cache/config trees the
# provisioner populated, and the empty ``~/.local/bin`` directory. ``rmdir``
# leaves a non-empty bin directory alone and ``|| true`` keeps an absent one at
# exit 0.
UV_DATA_CLEANUP_COMMAND = (
    'rm -f "$HOME/.local/bin/ruff"; '
    'rm -rf "$HOME/.local/share/uv" "$HOME/.cache/uv" "$HOME/.config/uv"; '
    'rmdir "$HOME/.local/bin" 2>/dev/null || true'
)

# Same guarded side-effect reversal as the uv teardown: the /usr/sbin wrapper
# and the /snap symlink the RedHat bring-up wrote, no-ops where absent.
SNAP_SIDE_EFFECTS_CLEANUP_COMMAND = (
    "sh -c 'if [ -x /usr/sbin/uv ]; then rm -f /usr/sbin/uv; fi; "
    "if [ -L /snap ]; then rm /snap; fi'"
)

# The RedHat snapd bring-up in one elevated shell: enable the units, link
# ``/snap`` and drop a ``/usr/sbin/uv`` exec wrapper into sudo's ``secure_path``.
# Each step is self-guarding so a re-run is a no-op.
SNAP_SETUP_COMMAND = (
    "sh -c 'set -e; "
    "systemctl enable --now snapd snapd.socket; "
    "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap; "
    '[ -x "/usr/sbin/uv" ] || printf "%s\\n" "#!/bin/sh" '
    f'"exec {SNAP_BIN_DIR}/uv \\"\\$@\\"" > /usr/sbin/uv; '
    "chmod 755 /usr/sbin/uv'"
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
    """Build the parser shared by the ruff examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_uv_snap(host: Host) -> Generator[OperationRequest]:
    """Install the uv snap with ``snap.package`` (Ubuntu and RedHat).

    Idempotent on the ``SnapPackages`` fact; writes system state, so the request
    is flagged ``sudo=True``. Branch-free, so the sequence is identical in both
    phases.
    """
    yield op(
        snap.package,
        name="Install uv",
        packages=UV_SNAPS,
        classic=True,
        sudo=True,
    )


def install_uv_apk(host: Host) -> Generator[OperationRequest]:
    """Install uv with ``apk.packages`` (Alpine, which has no ``sudo``).

    Idempotent on ``ApkInstalledPackages``; the request is flagged ``doas=True``
    and the driver runs the passwordless ``doas -n apk add uv`` its doas config
    allows.
    """
    yield op(
        apk.packages,
        name="Install uv",
        packages=UV_PACKAGES,
        doas=True,
    )


def install_snapd_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL and install the snap client -- the RedHat pre-snap step.

    Two ordered ``dnf.packages`` requests (the ``snapd`` RPM lives in EPEL, which
    a bare EL host does not enable); each is idempotent, and the separate requests
    let the second ``dnf`` run read the repository file the first installed. Both
    write the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install snapd",
        packages=SNAPD_PACKAGES,
        sudo=True,
    )


def install_ruff(host: Host) -> Generator[OperationRequest]:
    """Install Ruff through uv with ``ruff.installed``.

    The unprivileged tail every ruff example depends on: ``uv tool install ruff``
    drops the ``ruff`` binary into the connecting user's ``~/.local/bin`` (on the
    login PATH), which is where the facts and operations look for it. No
    ``sudo``/``doas`` flag -- ``uv tool`` manages the user's own tool directory.
    Idempotent on the installed-ruff version fact, so a converged host sends
    nothing.
    """
    yield op(
        ruff.installed,
        name="Install ruff",
        version=RUFF_VERSION,
        installer="uv",
    )


def remove_ruff(host: Host) -> Generator[OperationRequest]:
    """Uninstall Ruff through uv (unprivileged, fact-gated).

    ``ruff.installed`` with ``present=False`` reads the version fact and only
    then renders ``uv tool uninstall ruff``; the tool bin belongs to the
    connecting user, so no escalation flag.
    """
    yield op(
        ruff.installed,
        name="Remove ruff",
        present=False,
        installer="uv",
    )


def remove_uv_snap_only(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: remove the astral-uv snap; its snapd is image-owned, keep."""
    yield op(
        snap.package,
        name="Remove uv",
        packages=UV_SNAPS,
        present=False,
        sudo=True,
    )


def remove_uv_redhat(host: Host) -> Generator[OperationRequest]:
    """RedHat: snap, then units, then packages -- reverse of the bring-up."""
    yield op(
        snap.package,
        name="Remove uv",
        packages=UV_SNAPS,
        present=False,
        sudo=True,
    )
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


def remove_uv_apk(host: Host) -> Generator[OperationRequest]:
    """Alpine: delete the uv apk; ``doas`` because there is no ``sudo``."""
    yield op(
        apk.packages,
        name="Remove uv",
        packages=UV_PACKAGES,
        present=False,
        doas=True,
    )


# Each inventory family's uv-provisioning deploy -- its package manager, its
# uv-providing package and its escalator. The two snap families share the deploy;
# only Alpine swaps the apk for it. RedHat runs a snapd bring-up ahead of it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_uv_snap,
    "RedHat": install_uv_snap,
    "Alpine": install_uv_apk,
}


async def _run_shell(
    entries: list[dict[str, Any]],
    command: str,
    *,
    sudo: bool = True,
) -> None:
    """Fan one ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here. An action's
    exit status is data, so a non-zero result is raised as a ``CommandError``
    naming the host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        if sudo:
            results = await gather_action(hosts, Shell, command=command, sudo=True)
        else:
            results = await gather_action(hosts, Shell, command=command)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            shown = f"sudo {command}" if sudo else command
            raise CommandError(
                name,
                shown,
                result["exit_status"],
                result["stderr"],
            )


async def _link_ruff_on_path(entries: list[dict[str, Any]]) -> None:
    """Symlink the uv tool binary into ``/usr/local/bin`` where PATH lacks it.

    The visibility tail after :func:`install_ruff`: run per family group (the
    escalator is spelled into the command, so the guard tests the *connecting
    user's* PATH), each group through one ``gather_action`` of unprivileged
    ``Shell`` requests. Fresh ``Host`` objects are built and closed per group; a
    non-zero exit is raised as a ``CommandError`` naming the host and the
    command.
    """
    for family, command in PATH_LINK_COMMANDS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if not group:
            continue
        hosts = [Host.from_inventory(entry) for entry in group]
        try:
            results = await gather_action(hosts, Shell, command=command)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, command, result["exit_status"], result["stderr"]
                )


async def _unlink_ruff(entries: list[dict[str, Any]]) -> None:
    """Remove the provisioner's ``/usr/local/bin/ruff`` symlink, family by family.

    Runs after :func:`remove_ruff`: ``ruff.installed(present=False)`` resolves
    the tool through the very symlink this removes, and uv must still be on PATH
    for the uninstall itself. One unprivileged ``Shell`` action per family group
    mirrors :func:`_link_ruff_on_path`; a non-zero exit is raised as a
    ``CommandError`` naming the host and the command.
    """
    for family, command in PATH_LINK_CLEANUP_COMMANDS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if not group:
            continue
        hosts = [Host.from_inventory(entry) for entry in group]
        try:
            results = await gather_action(hosts, Shell, command=command)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, command, result["exit_status"], result["stderr"]
                )


async def provision_ruff(inventory: list[dict[str, Any]]) -> None:
    """Install uv, then Ruff, on every host of the three supported families.

    On RedHat snapd is brought up first (the EPEL ``snapd`` install, then the
    elevated snap setup action), then uv is installed per family from
    :data:`PROVISIONERS` -- one ``run`` per family, so no host is contacted by a
    package manager it does not have. Once a host carries uv, the
    :func:`install_ruff` deploy installs Ruff into the user's tool bin and
    :func:`_link_ruff_on_path` makes it resolve on the non-login PATH. An entry
    of an unknown family is skipped entirely, so a bare-ruff request is never
    sent to a host with no uv. Returns nothing and prints nothing; the caller
    owns the output.

    An unreachable host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failed install raises ``CommandError`` naming the host
    and the command.
    """
    provisioned: list[dict[str, Any]] = []

    # RedHat: bring snapd up from EPEL before the uv snap can install.
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if redhat:
        await run(redhat, install_snapd_dnf)
        await _run_shell(redhat, SNAP_SETUP_COMMAND)
        await run(redhat, install_uv_snap)
        provisioned.extend(redhat)

    # Ubuntu (ships snapd) and Alpine: the uv package itself, one run per family.
    for family, deploy in PROVISIONERS.items():
        if family == "RedHat":
            continue
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
            provisioned.extend(entries)

    # Every host that now has uv: install Ruff into the user's tool bin, then
    # make the user-level binary resolve on the non-login PATH the fact commands
    # and operations use (Ubuntu/Alpine lack ~/.local/bin there).
    if provisioned:
        await run(provisioned, install_ruff)
        await _link_ruff_on_path(provisioned)


async def deprovision_ruff(inventory: list[dict[str, Any]]) -> None:
    """Remove Ruff everywhere, then the uv stack per family.

    The mirror of :func:`provision_ruff`: the user-level tool goes first (it
    needs uv and the PATH symlink still resolving), then the symlink and uv user
    data, then each family's uv carrier. Unknown families are never contacted.
    Same error contract: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a
    failing transaction or shell.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if supported:
        await run(supported, remove_ruff)
        await _unlink_ruff(supported)
        await _run_shell(supported, UV_DATA_CLEANUP_COMMAND, sudo=False)

    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if ubuntu:
        await run(ubuntu, remove_uv_snap_only)

    alpine = [entry for entry in inventory if entry.get("family") == "Alpine"]
    if alpine:
        await run(alpine, remove_uv_apk)

    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if redhat:
        await run(redhat, remove_uv_redhat)
        await _run_shell(redhat, SNAP_SIDE_EFFECTS_CLEANUP_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether ruff should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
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

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} ruff on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_ruff(inventory)
        else:
            await deprovision_ruff(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== ruff ready (ruff --version runs on the login user's PATH) ==")
    else:
        print("== ruff removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
