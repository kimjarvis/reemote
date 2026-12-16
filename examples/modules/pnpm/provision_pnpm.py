# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision pnpm on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``pnpm`` module drives the ``pnpm`` binary and deliberately does
not install it, and the facts drop pyinfra's ``requires_command`` gating, so a
missing client exits 127 and raises ``CommandNotFoundError`` rather than
answering quietly. The other example scripts assume pnpm is already present,
do not call this script to install it, and only import utility functions such
as :func:`inventory_parser` and :func:`pnpm_global_path` from here. Run this
script separately to provision the hosts before the examples, or deprovision
them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions the
standalone pnpm client on every host of the Ubuntu, RedHat and Alpine families;
``--present False`` (``-p False``, also accepted as ``-p=False``) removes it and
returns the hosts to their previous state. This script owns supporting software
only -- not the disposable per-example projects, packages and other artifacts
the examples create and undo themselves.

Provisioning is the reemote equivalent of pnpm's official standalone installer,
which provides a self-contained binary and needs no pre-installed Node.js::

    curl -fsSL https://get.pnpm.io/ | sh -

The installer works on the glibc hosts of Ubuntu and RedHat (which need
``libatomic.so.1``) and on the musl hosts of Alpine. Provisioning runs in four
barriers. First each family installs its ``libatomic`` prerequisite through its
own package manager -- ``libatomic1`` with ``apt.packages`` and ``sudo`` on
Ubuntu, ``libatomic`` with ``dnf.packages`` and ``sudo`` on RedHat, and
``libatomic`` with ``apk.packages`` and passwordless ``doas`` on Alpine -- each
idempotent on its installed-packages fact. The installer itself uses ``curl``
or ``wget``; the demo images already carry one of them (``wget`` on Ubuntu and
Alpine, ``curl`` on RedHat), so no downloader package is added. Next a
``files.download`` deploy stages the official installer at
``/tmp/reemote-pnpm-install.sh`` on every host, then an unprivileged ``Shell``
action runs it only when ``~/.local/share/pnpm/bin/pnpm`` is still missing.
``PNPM_NO_MODIFY_PATH=1`` keeps the installer from editing the user's shell
profiles. A second unprivileged action retargets pnpm's ``global-bin-dir`` to
``~/.local/bin`` (created if needed), because pnpm refuses ``--global add``
unless its configured global bin directory is on ``PATH``
(``ERR_PNPM_GLOBAL_BIN_DIR_NOT_IN_PATH``); :func:`pnpm_global_path` reads the
setting back and prepends it to the ``PATH`` of the global-write example.
Finally, a guarded family-keyed symlink links
``$HOME/.local/share/pnpm/bin/pnpm`` into ``/usr/local/bin/pnpm`` -- the
directory already on every family's non-login SSH ``PATH`` -- with ``sudo`` on
Ubuntu and RedHat and passwordless ``doas -n`` on the sudo-less Alpine image.

Deprovisioning reverses that installation. An unprivileged cleanup action
deletes the ``global-bin-dir`` setting while the binary can still answer, then
removes ``~/.local/share/pnpm`` (the client, shims and content-addressable
store), pnpm's ``~/.cache/pnpm`` and ``~/.local/state/pnpm`` directories, the
staged installer and empty ``~/.config/pnpm``/``~/.local/bin`` directories. A
second family-keyed action removes ``/usr/local/bin/pnpm`` only when its
``readlink`` target is this user's ``~/.local/share/pnpm/bin/pnpm``, so any
other link the host already owned survives. The RedHat half removes the
``libatomic`` RPM this script installed; Ubuntu's base image already ships
``libatomic1`` and Alpine's ships ``libatomic`` as pre-existing base packages,
so they are left in place rather than risking the removal of unrelated
dependencies. Every step is guarded or idempotent, so deprovisioning an
already-clean host is a no-op.

The module is both importable (``from provision_pnpm import provision_pnpm``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/pnpm/provision_pnpm.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_pnpm.py`` rather than ``install.py`` or ``provision.py``: the
flatpak, server, gem, lxd, go, cargo, npm and mysql example directories already
own those module names, and the offline example harness imports every example
in one process, where a reused basename would resolve ``from ... import``
against the wrong directory's cached helper.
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
    apt,
    dnf,
    files,
    gather_action,
    op,
    run,
    validate_inventory,
)

# pnpm's official standalone installer and the unprivileged staging path the
# deploy writes it to. The script is fetched by the target itself with curl or
# wget and run via ``sh``, so it needs no executable bit.
PNPM_INSTALL_URL = "https://get.pnpm.io/install.sh"
PNPM_INSTALL_SCRIPT = "/tmp/reemote-pnpm-install.sh"

# Families the pnpm examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The shared-library prerequisite each family needs for the standalone pnpm
# binary. Ubuntu's and Alpine's demo images already ship their packages, so the
# install requests are idempotent no-ops there; Enterprise Linux lacks
# ``libatomic`` and needs it installed.
PREREQUISITE_PACKAGES = {
    "Ubuntu": ("libatomic1",),
    "RedHat": ("libatomic",),
    "Alpine": ("libatomic",),
}

# Run the staged installer unless it already produced the client shim, so a
# second provisioning run is a no-op. ``PNPM_NO_MODIFY_PATH=1`` keeps the
# installer from appending PATH lines to the user's shell profiles (pnpm 12.16+
# supports it; the default latest release is newer).
PNPM_INSTALL_COMMAND = (
    '[ -x "$HOME/.local/share/pnpm/bin/pnpm" ] || '
    f'PNPM_NO_MODIFY_PATH=1 sh "{PNPM_INSTALL_SCRIPT}"'
)

# Point pnpm's global bin directory at ``~/.local/bin`` for the login user.
# pnpm refuses ``--global add`` when its global bin directory is not on PATH
# (``ERR_PNPM_GLOBAL_BIN_DIR_NOT_IN_PATH``); the sibling global-write example
# carries the directory in each request's ``env`` PATH through
# :func:`pnpm_global_path`.
PNPM_GLOBAL_BIN_DIR_COMMAND = (
    "set -e\n"
    'mkdir -p "$HOME/.local/bin"\n'
    'bin="$HOME/.local/share/pnpm/bin/pnpm"\n'
    'if [ "$("$bin" config get global-bin-dir)" != "$HOME/.local/bin" ]; then\n'
    '    "$bin" config set global-bin-dir "$HOME/.local/bin"\n'
    "fi"
)

# Link the standalone client into /usr/local/bin (already on every family's
# non-login SSH PATH) only when bare ``pnpm`` does not resolve; the escalator is
# embedded per family because the Alpine demo image has no ``sudo``.
PATH_LINK_COMMANDS = {
    family: (
        "command -v pnpm >/dev/null 2>&1 || { "
        f'{esc} ln -sf "$HOME/.local/share/pnpm/bin/pnpm" /usr/local/bin/pnpm; '
        "}"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}

# The unprivileged teardown, run before the symlink is unlinked: it removes the
# user's global-bin-dir setting while the binary can still answer, deletes the
# installer's tree and caches, removes the staged script, and removes empty
# parent directories. Every removal is guarded or ``-f``/``-rf``/``|| true`` so
# an already-clean host exits 0.
PNPM_DATA_CLEANUP_COMMAND = "\n".join(
    (
        "set -e",
        'bin="$HOME/.local/share/pnpm/bin/pnpm"',
        'if [ -x "$bin" ]; then',
        '    "$bin" config delete global-bin-dir >/dev/null 2>&1 || true',
        "fi",
        'rm -rf "$HOME/.local/share/pnpm"',
        'rm -rf "$HOME/.cache/pnpm"',
        'rm -rf "$HOME/.local/state/pnpm"',
        f'rm -f "{PNPM_INSTALL_SCRIPT}"',
        'rmdir "$HOME/.config/pnpm" 2>/dev/null || true',
        'rmdir "$HOME/.local/bin" 2>/dev/null || true',
    )
)

# The reversal of PATH_LINK_COMMANDS, spelled per family the same way (the
# guard runs unprivileged, only the ``rm`` self-elevates). Only a symlink whose
# target is this user's standalone pnpm is removed, so any other link the host
# owned before provisioning survives.
PATH_LINK_CLEANUP_COMMANDS = {
    family: (
        "rc=0; "
        't=$(readlink "/usr/local/bin/pnpm" 2>/dev/null || true); '
        'case "$t" in '
        '"$HOME/.local/share/pnpm/bin/pnpm") '
        f'{esc} rm -f "/usr/local/bin/pnpm" || rc=1 ;; '
        "esac; "
        'exit "$rc"'
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}

# What the global-write example's requests run with. pnpm reads
# ``global-bin-dir`` back from its user config, so where it names an existing
# directory that directory is prepended to the session PATH for the duration of
# one request; where it does not, the host's own PATH is echoed unchanged and
# pnpm's refusal, if it comes, stays visible.
PNPM_GLOBAL_PATH_COMMAND = (
    "sh -c 'd=\"$(pnpm config get global-bin-dir 2>/dev/null)\"; "
    "if [ -n \"$d\" ] && [ -d \"$d\" ]; then "
    'printf "%s:%s\\n" "$d" "$PATH"; '
    "else printf \"%s\\n\" \"$PATH\"; fi'"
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
    """Build the parser shared by the pnpm examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_libatomic_apt(host: Host) -> Generator[OperationRequest]:
    """Install the Ubuntu libatomic1 package (idempotent, elevated)."""
    yield op(
        apt.packages,
        name="Install libatomic1",
        packages=PREREQUISITE_PACKAGES["Ubuntu"],
        sudo=True,
    )


def install_libatomic_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the RedHat libatomic package (idempotent, elevated)."""
    yield op(
        dnf.packages,
        name="Install libatomic",
        packages=PREREQUISITE_PACKAGES["RedHat"],
        sudo=True,
    )


def install_libatomic_apk(host: Host) -> Generator[OperationRequest]:
    """Install the Alpine libatomic package (idempotent, passwordless doas).

    The Alpine image has no ``sudo``; its package database is writable through
    the passwordless ``doas -n`` rule its ``/etc/doas.conf`` carries.
    """
    yield op(
        apk.packages,
        name="Install libatomic",
        packages=PREREQUISITE_PACKAGES["Alpine"],
        doas=True,
    )


def remove_libatomic_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the RedHat libatomic package this script installed.

    Only RedHat gets a removal: Ubuntu's base image already ships
    ``libatomic1`` and Alpine's ships ``libatomic``, so removing either would
    disturb pre-existing base packages (on Ubuntu it would cascade into
    unrelated compiler dependencies).
    """
    yield op(
        dnf.packages,
        name="Remove libatomic",
        packages=PREREQUISITE_PACKAGES["RedHat"],
        present=False,
        sudo=True,
    )


PREREQUISITE_DEPLOYS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_libatomic_apt,
    "RedHat": install_libatomic_dnf,
    "Alpine": install_libatomic_apk,
}

DEPROVISION_PACKAGE_DEPLOYS: dict[
    str, Callable[[Host], Generator[OperationRequest]]
] = {
    "RedHat": remove_libatomic_dnf,
}


def download_pnpm_installer(host: Host) -> Generator[OperationRequest]:
    """Stage pnpm's official installer with ``files.download``.

    The host fetches the script itself with ``curl`` or ``wget`` into
    ``/tmp/reemote-pnpm-install.sh``; no control-side fetch or scp transfer is
    involved, and the request is idempotent on the ``File`` fact. The request
    is unprivileged -- ``/tmp`` is writable by the connecting user -- so no
    elevation flag is set.
    """
    yield op(
        files.download,
        name="Download pnpm installer",
        src=PNPM_INSTALL_URL,
        dest=PNPM_INSTALL_SCRIPT,
        mode="0644",
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Run one unprivileged ``Shell`` command over ``entries`` and check it.

    An action's exit status is data, so a non-zero result is raised as a
    ``CommandError`` naming the host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def _link_pnpm_on_path(entries: list[dict[str, Any]]) -> None:
    """Expose pnpm in ``/usr/local/bin`` where the SSH PATH lacks it."""
    for family, command in PATH_LINK_COMMANDS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if group:
            await _run_shell(group, command)


async def _unlink_pnpm(entries: list[dict[str, Any]]) -> None:
    """Remove the provisioner's ``/usr/local/bin`` symlink, family by family."""
    for family, command in PATH_LINK_CLEANUP_COMMANDS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if group:
            await _run_shell(group, command)


async def pnpm_global_path(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """``{host: PATH}`` for the requests that write to pnpm's global tree.

    pnpm refuses ``--global add`` unless its configured global bin directory is
    on ``PATH``. The examples run in a non-login shell that does not export
    ``~/.local/bin``, so each global write carries its own ``PATH``: the
    constant :data:`PNPM_GLOBAL_PATH_COMMAND` reads the setting back on the host
    and echoes it prepended to the session ``PATH``, and a host with nothing to
    add echoes the session ``PATH`` untouched. Values are resolved before the
    deploy, so the request sequence stays identical on every host and only the
    ``env`` text differs; a host the read could not reach is simply absent from
    the map, and the example then sends the request with the environment it was
    given.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        results = await gather_action(hosts, Shell, command=PNPM_GLOBAL_PATH_COMMAND)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    paths: dict[str, str] = {}
    for name, result in results.items():
        value = (result["stdout"] or "").strip()
        if result["exit_status"] == 0 and value:
            paths[name] = value
    return paths


async def provision_pnpm(inventory: list[dict[str, Any]]) -> None:
    """Install pnpm on every host of the three supported families.

    Entries of an unknown family are left alone entirely. Four barriers run in
    order: family-keyed prerequisite package deploys (``libatomic1``/``libatomic``),
    a ``run`` of :func:`download_pnpm_installer` staging the official installer,
    unprivileged ``Shell`` actions executing it where the client shim is absent
    and setting ``global-bin-dir``, and :func:`_link_pnpm_on_path` linking the
    client into ``/usr/local/bin``. Returns nothing and prints nothing -- it is
    a pure helper; the caller owns the output.

    Each ``run`` drives its deploy to completion over the real SSH transport
    and closes the hosts it opened. An unreachable host raises
    ``HostConnectionError``; a failed download, installer run, symlink step or
    package transaction raises ``CommandError`` naming the host and the
    command. The embedded ``sudo``/``doas -n`` escalators run inside shell
    commands, so a rejected escalation also surfaces as a ``CommandError``
    rather than ``PrivilegeError``. With no supported host in the inventory
    nothing is contacted.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return
    for family, deploy in PREREQUISITE_DEPLOYS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if group:
            await run(group, deploy)
    await run(entries, download_pnpm_installer)
    await _run_shell(entries, PNPM_INSTALL_COMMAND)
    await _run_shell(entries, PNPM_GLOBAL_BIN_DIR_COMMAND)
    await _link_pnpm_on_path(entries)


async def deprovision_pnpm(inventory: list[dict[str, Any]]) -> None:
    """Remove pnpm and its user-level data on every supported inventory host.

    The mirror of :func:`provision_pnpm`: unknown families are left alone
    entirely. The unprivileged cleanup action runs first (so the binary can
    delete its ``global-bin-dir`` setting before it is removed), then the
    family-keyed symlink cleanup reverses the PATH link, then the RedHat
    prerequisite removal deletes the ``libatomic`` RPM. Same error contract:
    ``HostConnectionError`` for an unreachable host and ``CommandError`` naming
    the host for a failing shell or package removal.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return
    await _run_shell(entries, PNPM_DATA_CLEANUP_COMMAND)
    await _unlink_pnpm(entries)
    for family, deploy in DEPROVISION_PACKAGE_DEPLOYS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if group:
            await run(group, deploy)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether pnpm should be present (True) or absent (False)",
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
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} pnpm on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_pnpm(inventory)
        else:
            await deprovision_pnpm(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== pnpm ready (pnpm --version runs on the host) ==")
    else:
        print("== pnpm removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
