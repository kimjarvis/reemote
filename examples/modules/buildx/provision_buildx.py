# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Docker and the Buildx plugin on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``buildx`` module drives the Docker CLI with the Buildx plugin and
deliberately installs neither Docker nor the plugin. The three families reemote
supports are covered -- Ubuntu through ``apt.packages`` under ``sudo``, RedHat
through ``dnf.repo`` and ``dnf.packages`` under ``sudo``, and Alpine through
``apk.packages`` under passwordless ``doas`` -- and the Docker daemon is started
and enabled with the family's init system (``systemd.service`` on Ubuntu and
RedHat, ``openrc.service`` on Alpine).

The other example scripts in this directory assume Docker and Buildx are
already present on their hosts and do not call this script to install them; they
only import utility functions such as :func:`inventory_parser` and
:func:`privilege_kwargs` from here. Run this script separately to provision the
hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions Docker
and the Buildx plugin:

* Ubuntu installs ``docker.io`` and ``docker-buildx`` from the archive. Ubuntu's
  own ``docker.io`` package does not carry the Buildx plugin, so
  ``docker-buildx`` supplies the ``/usr/libexec/docker/cli-plugins/docker-buildx``
  binary that makes ``docker buildx version`` work.
* RedHat adds the vendor's Enterprise Linux channel as
  ``/etc/yum.repos.d/reemote-docker-ce.repo`` with ``dnf.repo`` (the
  ``centos/$releasever/$basearch/stable`` tree, which dnf expands per host) and
  installs the CE set ``docker-ce``, ``docker-ce-cli``, ``containerd.io`` and
  ``docker-buildx-plugin``. The base repositories carry no Docker packages.
* Alpine installs the ``docker`` meta-package plus ``docker-cli-buildx``, the
  separate package that provides the Buildx CLI plugin, and writes
  ``/etc/docker/daemon.json`` disabling iptables, ip6tables and the default
  bridge and selecting the vfs storage driver. Before writing that file the
  provisioner saves any pre-existing ``daemon.json`` in a state directory so
  teardown can restore it. The Alpine demo guests run a virt kernel without the
  overlay or netfilter modules, so the daemon cannot start with its defaults;
  the Buildx examples create their BuildKit builders with host networking
  instead.

``--present False`` (``-p False``, also accepted as ``-p=False``) reverses the
same installations while preserving pre-existing host files: the socket-activated
systemd units are quiesced before the packages go, Ubuntu purges ``docker.io``
and ``docker-buildx``, RedHat removes the CE packages then the repository file,
and Alpine stops and disables the ``docker`` OpenRC service and removes its
packages. A guarded elevated shell then restores any pre-existing Alpine
``/etc/docker/daemon.json`` (or removes the helper-written config), removes
Docker's ``/var/lib/docker`` storage only when that directory did not exist
before provisioning, and resets failed unit state. Every operation request is
fact-gated, so a converged host plans no change and a second provisioning or
deprovisioning run is a no-op; the Alpine config and storage state files are
recorded once per provisioning cycle and removed on deprovision.

This script is responsible only for installing and uninstalling supporting
software, not for undoing every change made by the example scripts. Each
example snapshots and restores its own host changes -- temporary builders,
build contexts, configs, cache directories, loaded image tags, the temporary
BuildKit driver image it pulled, and the original active builder when one was
captured -- so the shared demo hosts come back as the sweep found them.

Provisioning is the reemote equivalent of::

    sudo apt install -y docker.io docker-buildx                  # Ubuntu
    sudo dnf install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin  # RedHat
    sudo systemctl enable --now docker                           # Ubuntu and RedHat
    doas apk add docker docker-cli-buildx                        # Alpine
    doas rc-update add docker default && doas rc-service docker start  # Alpine

The module is both importable (``from provision_buildx import
provision_buildx``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``),
for example::

    uv run python examples/modules/buildx/provision_buildx.py --inventory inventory.json --present True
    uv run python examples/modules/buildx/provision_buildx.py --inventory inventory.json --present False

Use ``--present False`` to deprovision. The basename is deliberately
``provision_buildx.py`` rather than ``install.py`` or ``provision.py`` so a
bare-name import from an example script never resolves against another example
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
    apk,
    apt,
    dnf,
    files,
    gather_action,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)

# Families the Buildx examples cover. All three reemote families are
# supported; an inventory entry of any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: Ubuntu and RedHat ship passwordless sudo,
# while a stock Alpine image ships only passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The Ubuntu archive package set: the Docker engine/CLI plus the separate
# Buildx plugin package. A module-level tuple so request kwargs stay hashable.
UBUNTU_BUILDX_PACKAGES = ("docker.io", "docker-buildx")

# The vendor's Enterprise Linux channel, spelled the way ``dnf.repo`` wants it:
# a repository *name* it writes into ``/etc/yum.repos.d/<name>.repo`` plus the
# fields of the single section for ``stable``. dnf -- not the shell, not this
# file -- expands the ``$``-variables per host, keeping one constant valid
# across releases. The id is this example's own rather than the vendor's
# ``docker-ce-stable`` so it never collides with a multi-section vendor file
# another role downloads.
DNF_REPO_ID = "reemote-docker-ce"
DNF_REPO_BASEURL = (
    "https://download.docker.com/linux/centos/$releasever/$basearch/stable"
)
DNF_REPO_DESCRIPTION = "Docker CE Stable - $basearch"
DNF_REPO_GPGKEY = "https://download.docker.com/linux/centos/gpg"

# The CE package set: the engine, its CLI, the runtime the engine needs and the
# Buildx CLI plugin.
REDHAT_BUILDX_PACKAGES = (
    "docker-ce",
    "docker-ce-cli",
    "containerd.io",
    "docker-buildx-plugin",
)

# The Alpine package set: the Docker meta-package (daemon, CLI, OpenRC script)
# plus the separate Buildx CLI plugin package.
ALPINE_BUILDX_PACKAGES = ("docker", "docker-cli-buildx")

# The Alpine demo guests run a virt kernel without the overlay or netfilter
# modules, so their Docker daemon cannot start with the defaults. This minimal
# daemon configuration keeps the daemon usable for the Buildx examples: no
# iptables/ip6tables and no default bridge (the examples create their BuildKit
# builders with host networking) and the vfs storage driver.
ALPINE_DAEMON_CONFIG_PATH = "/etc/docker/daemon.json"
ALPINE_DAEMON_CONFIG = (
    "{\n"
    '  "iptables": false,\n'
    '  "ip6tables": false,\n'
    '  "bridge": "none",\n'
    '  "storage-driver": "vfs"\n'
    "}\n"
)

# Bookkeeping state for teardown. The Alpine daemon state directory snapshots a
# pre-existing daemon.json, whether /etc/docker pre-existed, and whether this
# provisioner has already taken the snapshot. The storage state file records
# whether /var/lib/docker existed before provisioning so teardown never deletes
# pre-existing Docker storage. Both live outside /etc/docker so package removal
# cannot disturb them.
ALPINE_DAEMON_STATE_DIR = "/var/lib/reemote-buildx-daemon"
ALPINE_DAEMON_BACKUP_PATH = f"{ALPINE_DAEMON_STATE_DIR}/daemon.json"
ALPINE_DAEMON_KEEP_DIR_PATH = f"{ALPINE_DAEMON_STATE_DIR}/keep-dir"
ALPINE_DAEMON_MANAGED_PATH = f"{ALPINE_DAEMON_STATE_DIR}/managed"
STORAGE_STATE_PATH = "/var/lib/reemote-buildx-storage"

# Snapshot Alpine's existing daemon config before the deploy writes it. The
# managed marker makes repeated provisioning runs idempotent.
ALPINE_DAEMON_BACKUP_COMMAND = (
    "sh -c 'state="
    + ALPINE_DAEMON_STATE_DIR
    + "; if [ ! -f "
    + ALPINE_DAEMON_MANAGED_PATH
    + " ]; then mkdir -p \"$state\" || exit 1; "
    + "if [ -f "
    + ALPINE_DAEMON_CONFIG_PATH
    + " ]; then cp -p "
    + ALPINE_DAEMON_CONFIG_PATH
    + " "
    + ALPINE_DAEMON_BACKUP_PATH
    + " || exit 1; fi; "
    + "if [ -d /etc/docker ]; then : > "
    + ALPINE_DAEMON_KEEP_DIR_PATH
    + " || exit 1; fi; "
    + ": > "
    + ALPINE_DAEMON_MANAGED_PATH
    + " || exit 1; fi'"
)

# Restore the pre-existing Alpine config (or remove the helper-written one) and
# clean up the snapshot state. Without a keep-dir marker the helper-created
# /etc/docker is removed when it is empty.
ALPINE_DAEMON_RESTORE_COMMAND = (
    "sh -c 'state="
    + ALPINE_DAEMON_STATE_DIR
    + "; if [ -f "
    + ALPINE_DAEMON_MANAGED_PATH
    + " ]; then mkdir -p /etc/docker || exit 1; "
    + "if [ -f "
    + ALPINE_DAEMON_BACKUP_PATH
    + " ]; then mv -f "
    + ALPINE_DAEMON_BACKUP_PATH
    + " "
    + ALPINE_DAEMON_CONFIG_PATH
    + " || exit 1; else rm -f "
    + ALPINE_DAEMON_CONFIG_PATH
    + " || exit 1; fi; "
    + "if [ ! -f "
    + ALPINE_DAEMON_KEEP_DIR_PATH
    + " ]; then rmdir /etc/docker 2>/dev/null || true; fi; "
    + "rm -rf \"$state\" || exit 1; fi'"
)

# Take both socket-activated systemd units down *before* the packages go, so
# removing the package does not leave a live socket unit with no configuration
# behind. The trailing ``true`` keeps the step a no-op on hosts without
# systemd (Alpine) or without Docker.
SOCKET_QUIESCE_COMMAND = (
    "sh -c 'systemctl stop docker.service docker.socket 2>/dev/null; true'"
)

# Record whether Docker's storage directory existed before provisioning. The
# marker is written once per provisioning cycle; teardown consults it before
# removing /var/lib/docker so pre-existing storage is preserved.
STORAGE_STATE_RECORD_COMMAND = (
    "sh -c 'if [ ! -f "
    + STORAGE_STATE_PATH
    + " ]; then if [ -d /var/lib/docker ]; then printf keep > "
    + STORAGE_STATE_PATH
    + " || exit 1; else printf remove > "
    + STORAGE_STATE_PATH
    + " || exit 1; fi; fi'"
)

# Docker's image/build cache storage is not package payload, so package removal
# leaves it behind. Only remove it when provisioning recorded that it did not
# exist before; otherwise leave pre-existing storage alone.
STORAGE_CLEANUP_COMMAND = (
    "sh -c 'if [ -f "
    + STORAGE_STATE_PATH
    + " ]; then state=$(cat "
    + STORAGE_STATE_PATH
    + "); if [ \"$state\" = remove ] && [ -d /var/lib/docker ]; then "
    + "rm -rf /var/lib/docker || exit 1; fi; rm -f "
    + STORAGE_STATE_PATH
    + " || exit 1; fi'"
)

# Clear any failed state the removed units left behind, after a daemon-reload
# has made systemd forget the purged unit files. Guarded so it is a no-op on
# hosts without systemd or Docker.
UNIT_STATE_RESET_COMMAND = (
    "sh -c 'systemctl daemon-reload 2>/dev/null; "
    "systemctl reset-failed docker.service docker.socket 2>/dev/null; true'"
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
    """Build the parser shared by the Buildx examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def install_buildx_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install Docker and the Buildx plugin on Ubuntu with ``apt.packages``.

    The Ubuntu half. ``apt.packages`` is idempotent on the ``AptPackages`` fact:
    a host that already has both packages plans no change. Installing writes
    the root-owned dpkg database, and the daemon request writes the unit state,
    so both are flagged ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install Docker Engine and the Buildx plugin",
        packages=UBUNTU_BUILDX_PACKAGES,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Start and enable the Docker daemon",
        service="docker",
        running=True,
        enabled=True,
        sudo=True,
    )


def install_buildx_redhat(host: Host) -> Generator[OperationRequest]:
    """Add the vendor channel, install the CE set and start the daemon.

    The RedHat half, as three ordered requests in one branch-free deploy so the
    prepare and apply sequences match: ``dnf.repo`` is idempotent on the
    ``DnfRepoFile`` fact it reads back, ``dnf.packages`` is idempotent on the
    installed-packages fact, and ``systemd.service`` is idempotent on the unit
    state. All three write root-owned state -- the repository file, the rpm
    database and the unit -- so all three are flagged ``sudo=True``.
    """
    yield op(
        dnf.repo,
        name="Add the Docker CE repository",
        src=DNF_REPO_ID,
        baseurl=DNF_REPO_BASEURL,
        description=DNF_REPO_DESCRIPTION,
        gpgkey=DNF_REPO_GPGKEY,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install Docker Engine and the Buildx plugin",
        packages=REDHAT_BUILDX_PACKAGES,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Start and enable the Docker daemon",
        service="docker",
        running=True,
        enabled=True,
        sudo=True,
    )


def install_buildx_alpine(host: Host) -> Generator[OperationRequest]:
    """Install Docker and Buildx and start the OpenRC daemon on Alpine.

    The Alpine half. ``apk.packages`` is idempotent on the
    ``ApkInstalledPackages`` fact, ``files.install`` on the daemon config
    content, and ``openrc.service`` on the OpenRC service and runlevel facts.
    Before this deploy runs, :func:`provision_buildx` snapshots any pre-existing
    ``/etc/docker/daemon.json`` so teardown can restore it. All three requests
    write root-owned state, so all three are flagged ``doas=True``: a stock
    Alpine image has no ``sudo``, and the driver runs the passwordless
    ``doas -n`` commands its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install Docker and the Buildx plugin",
        packages=ALPINE_BUILDX_PACKAGES,
        doas=True,
    )
    yield op(
        files.install,
        name="Write the Alpine Docker daemon config",
        content=ALPINE_DAEMON_CONFIG,
        dest=ALPINE_DAEMON_CONFIG_PATH,
        mode="0644",
        doas=True,
    )
    yield op(
        openrc.service,
        name="Start and enable the Docker daemon",
        service="docker",
        running=True,
        enabled=True,
        doas=True,
    )


def remove_buildx_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Uninstall Docker and the Buildx plugin on Ubuntu with ``apt.packages``.

    The Ubuntu deprovisioning half. ``present=False`` and ``purge=True`` drop
    the packages and their config trees; the request is fact-gated on
    ``AptPackages`` and writes the root-owned dpkg database, so it is flagged
    ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Remove Docker Engine and the Buildx plugin",
        packages=UBUNTU_BUILDX_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_buildx_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove the CE packages, then the repository file, on RedHat.

    The RedHat deprovisioning half. The CE packages go first (their scriptlets
    stop the daemon on the way out), then ``dnf.repo(present=False)`` deletes
    only this helper's own ``reemote-docker-ce.repo`` file, leaving any vendor
    multi-section file alone. Both are fact-gated and elevated.
    """
    yield op(
        dnf.packages,
        name="Remove Docker Engine and the Buildx plugin",
        packages=REDHAT_BUILDX_PACKAGES,
        present=False,
        sudo=True,
    )
    yield op(
        dnf.repo,
        name="Remove the Docker CE repository",
        src=DNF_REPO_ID,
        present=False,
        sudo=True,
    )


def remove_buildx_alpine(host: Host) -> Generator[OperationRequest]:
    """Stop the OpenRC daemon, then remove the Alpine packages.

    The Alpine deprovisioning half, in reverse order of installation: the
    ``docker`` OpenRC service is stopped and disabled first, then
    ``docker-cli-buildx`` and ``docker`` are removed. Both requests are
    fact-gated and flagged ``doas=True``. After this deploy, an elevated
    ``Shell`` action restores any pre-existing ``/etc/docker/daemon.json`` (or
    removes the config this helper wrote).
    """
    yield op(
        openrc.service,
        name="Stop and disable the Docker daemon",
        service="docker",
        running=False,
        enabled=False,
        doas=True,
    )
    yield op(
        apk.packages,
        name="Remove Docker and the Buildx plugin",
        packages=ALPINE_BUILDX_PACKAGES,
        present=False,
        doas=True,
    )


# Each supported family's provisioning and deprovisioning deploy -- its package
# manager, elevated with sudo on Ubuntu/RedHat and passwordless doas on Alpine.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_buildx_ubuntu,
    "RedHat": install_buildx_redhat,
    "Alpine": install_buildx_alpine,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_buildx_ubuntu,
    "RedHat": remove_buildx_redhat,
    "Alpine": remove_buildx_alpine,
}


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over entries, per family.

    Each family's hosts are elevated with that family's own tool, so the
    Alpine half runs under ``doas`` while Ubuntu and RedHat run under ``sudo``.
    Fresh ``Host`` objects are closed in ``finally``; a non-zero exit raises
    ``CommandError`` naming the host and the command.
    """
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            results = await gather_action(
                hosts,
                Shell,
                command=command,
                **privilege_kwargs(family),
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, command, result["exit_status"], result["stderr"]
                )


async def provision_buildx(inventory: list[dict[str, Any]]) -> None:
    """Install Docker and Buildx on every Ubuntu, RedHat and Alpine host.

    Records pre-existing storage and Alpine daemon-config state with elevated
    shell hooks, then runs one deploy per family from :data:`PROVISIONERS`; the
    inventory is grouped by ``family`` first, so no host is contacted by a
    package manager it does not have, and an entry of an unknown family is left
    alone entirely. Returns nothing and prints nothing -- the caller owns the
    output. Each ``run`` drives its deploy to completion over the real SSH
    transport and closes the hosts it opened.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in PROVISIONERS
    ]
    if not supported:
        return
    await _run_shell(supported, STORAGE_STATE_RECORD_COMMAND)
    alpine = [entry for entry in supported if entry.get("family") == "Alpine"]
    if alpine:
        await _run_shell(alpine, ALPINE_DAEMON_BACKUP_COMMAND)
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_buildx(inventory: list[dict[str, Any]]) -> None:
    """Remove Docker and Buildx on every Ubuntu, RedHat and Alpine host.

    The mirror of :func:`provision_buildx`: quiesce the systemd socket units,
    ``run`` each family's removal deploy from :data:`DEPROVISIONERS` (stopping
    the Alpine OpenRC service before its packages go), restore or remove the
    Alpine daemon config recorded at provision time, remove Docker's
    ``/var/lib/docker`` storage only when provisioning recorded that it did not
    exist before, and reset failed unit state. Unknown families are left alone.
    Same error contract: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a
    failing transaction or shell step.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in DEPROVISIONERS
    ]
    if not supported:
        return
    await _run_shell(supported, SOCKET_QUIESCE_COMMAND)
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
    alpine = [entry for entry in supported if entry.get("family") == "Alpine"]
    if alpine:
        await _run_shell(alpine, ALPINE_DAEMON_RESTORE_COMMAND)
    await _run_shell(supported, STORAGE_CLEANUP_COMMAND)
    await _run_shell(supported, UNIT_STATE_RESET_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether buildx should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} buildx on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_buildx(inventory)
        else:
            await deprovision_buildx(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message --
        # no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== buildx ready (docker buildx version runs on the host) ==")
    else:
        print("== buildx removed (Docker, Buildx and helper files removed) ==")


if __name__ == "__main__":
    asyncio.run(main())
