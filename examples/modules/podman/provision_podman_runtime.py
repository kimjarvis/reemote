# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Podman (and the demo contexts) on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs -- the ``podman`` package, a Docker Compose v2 provider for ``podman
compose``, Podman's API socket/service, Alpine's ``nftables`` and a usable
storage driver configuration -- is the shared prerequisite for every other
script in this directory: the reemote ``podman`` namespace drives the ``podman``
command line (``podman build``, ``podman image``, ``podman ps``, ...) but never
installs it, so on a host without the binary every fact command exits 127 and
the gather or operation raises ``CommandNotFoundError``. The examples assume
Podman is already provisioned and do not call this script to install it; they
only import utility functions such as :func:`inventory_parser`,
:func:`privilege_kwargs` and :func:`gather_podman_fact` from here.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
Podman; ``--present False`` (``-p False``, also accepted as ``-p=False``)
uninstalls it and returns the hosts to their previous state. The provisioning
half installs the family's own package -- the ``podman`` deb, RPM or apk, with
Alpine's sudo-less image escalating through passwordless ``doas`` -- plus the
Docker Compose v2 CLI plugin the ``podman.compose`` example needs
(``docker-compose-v2`` from Ubuntu's archive, ``docker-compose-plugin`` from
the Docker CE channel on RedHat, and Alpine's ``docker-cli-compose`` and
``nftables`` apks), starts Podman's API socket/service (both Docker Compose v2
providers talk to Podman over it), selects ``nftables`` as Alpine's netavark
firewall driver through a ``containers.conf.d`` drop-in, makes sure Podman has a
usable storage driver (loading ``overlay`` or falling back to ``vfs`` under an
isolated graph root when the running kernel cannot load the module), and seeds
the two ``/srv`` demo contexts the build and compose examples document as
pre-existing. The teardown half removes the seeded contexts only where the
provisioner wrote them, removes the Alpine firewall drop-in, stops the API
socket/service, runs each family's package removal (and the RedHat repository
removal), restores any saved storage configuration and deletes Podman's runtime
storage, and unloads the overlay module again. It leaves unrelated pre-existing
host state alone and is idempotent in both directions.

The module is both importable (``from provision_podman_runtime import
provision_podman``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``), for
example::

    uv run python examples/modules/podman/provision_podman_runtime.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_podman_runtime.py`` rather than ``provision_podman.py``: the buildx
example directory already owns that module name, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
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
    gather_fact,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)

# Families the podman examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: rootful Podman writes root-owned storage
# and the Alpine demo image ships no ``sudo`` at all (only passwordless doas).
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# Package sets per family; a module-level tuple so the request kwargs stay
# hashable and identical in the prepare and apply phases. Each family adds its
# own Docker Compose v2 provider -- the binary Podman's ``podman compose``
# hands ``--project-directory`` to -- and Alpine adds the nftables backend it
# needs for netavark.
UBUNTU_PACKAGES = ("podman", "docker-compose-v2", "netavark", "aardvark-dns")
REDHAT_PACKAGES = ("podman", "docker-compose-plugin")
ALPINE_PACKAGES = ("podman", "nftables", "docker-cli-compose")

# The vendor's Enterprise Linux channel for the RedHat Compose plugin, spelled
# the way ``dnf.repo`` wants it (dnf expands the ``$`` variables per host).
# The id is this example's own rather than the vendor's ``docker-ce-stable`` so
# it never collides with a multi-section vendor file another role downloads.
DNF_REPO_ID = "reemote-podman-docker-ce"
DNF_REPO_BASEURL = (
    "https://download.docker.com/linux/centos/$releasever/$basearch/stable"
)
DNF_REPO_DESCRIPTION = "Docker CE Stable - $basearch"
DNF_REPO_GPGKEY = "https://download.docker.com/linux/centos/gpg"

# Alpine ships nftables but netavark's automatic firewall driver detection
# still looks for the absent iptables binary, so a drop-in selects nftables
# explicitly. The drop-in is the provisioner's own file and teardown removes it.
ALPINE_FIREWALL_CONFIG = '[network]\nfirewall_driver = "nftables"\n'
ALPINE_FIREWALL_CONFIG_PATH = (
    "/etc/containers/containers.conf.d/reemote-podman-nftables.conf"
)

# The two target-side trees the operation examples reference: podman.build
# builds from /srv/reemote-build with a VERSION build arg, and podman.compose
# brings /srv/reemote-compose up detached. Both files are written only when
# absent, so the step is idempotent and never clobbers an operator's own tree.
BUILD_CONTEXT_DIR = "/srv/reemote-build"
COMPOSE_CONTEXT_DIR = "/srv/reemote-compose"

CONTAINERFILE = """\
FROM alpine:3.20
ARG VERSION=dev
LABEL version="\\$VERSION"
RUN echo "built by reemote" >/out.txt
CMD ["cat", "/out.txt"]
"""

COMPOSE_FILE = """\
services:
  demo:
    image: docker.io/library/alpine:3.20
    command: ["sleep", "infinity"]
    network_mode: "none"
"""

# One elevated seeding shell: mkdir the two contexts, then a guarded here-doc
# per file (``[ ! -e ]`` keeps any pre-existing content). The command already
# lives inside the outer ``sh -c '...'`` elevation wrapper, so its bodies use
# no single quotes at all: an *unquoted* FILE delimiter with the one ``$``
# pre-escaped (``\\$VERSION``) keeps the Containerfile's literal text, and the
# ``>`` redirections and ``sleep`` arguments need no quoting.
SEED_CONTEXTS_COMMAND = (
    "sh -c 'set -e; "
    f"mkdir -p {BUILD_CONTEXT_DIR} {COMPOSE_CONTEXT_DIR}; "
    f"if [ ! -e {BUILD_CONTEXT_DIR}/Containerfile ]; then "
    f"cat > {BUILD_CONTEXT_DIR}/Containerfile <<FILE\n{CONTAINERFILE}FILE\nfi; "
    f"if [ ! -e {COMPOSE_CONTEXT_DIR}/compose.yaml ]; then "
    f"cat > {COMPOSE_CONTEXT_DIR}/compose.yaml <<FILE\n{COMPOSE_FILE}FILE\nfi'"
)

# The unseed of the two demo contexts, mirroring the seeding step's privilege:
# elevated, because the provisioner wrote root-owned files under the root-owned
# ``/srv``, and carried by its own ``sh -c`` so the whole compound command lands
# inside one escalation. It removes exactly the files the provisioner wrote,
# then rmdir's the trees (and /srv itself) only when they are left empty --
# rmdir cannot remove a non-empty directory, so an operator's own build or
# Compose project survives. The trailing ``true`` keeps the step a no-op when a
# path was never created.
CONTEXT_CLEANUP_COMMAND = (
    "sh -c 'rm -f /srv/reemote-build/Containerfile /srv/reemote-compose/compose.yaml; "
    "rmdir /srv/reemote-build /srv/reemote-compose /srv 2>/dev/null; true'"
)

# Make sure Podman has a storage driver it can use (see issue #131).
# ``/proc/filesystems`` already lists ``overlay`` once it is usable -- whether
# the running kernel just loaded the module or built it in -- so the command
# only tries ``modprobe`` when it is genuinely missing. If overlay still is not
# available (an Alpine host whose running kernel predates the installed
# ``linux-virt`` modules), select the ``vfs`` driver under an isolated graph
# root instead of failing every podman command. Any pre-existing
# ``storage.conf`` is saved for the teardown half; the fallback never touches an
# operator's existing container storage.
STORAGE_SETUP_COMMAND = (
    "sh -c '"
    "grep -qw overlay /proc/filesystems || "
    "modprobe overlay 2>/dev/null || true; "
    "if grep -qw overlay /proc/filesystems; then "
    "if [ -f /etc/containers/storage.conf.reemote-orig ]; then "
    "mv -f /etc/containers/storage.conf.reemote-orig "
    "/etc/containers/storage.conf; fi; "
    "rm -rf /var/lib/reemote-podman-vfs /run/reemote-podman-vfs; "
    "exit 0; fi; "
    "mkdir -p /etc/containers; "
    "if [ -f /etc/containers/storage.conf ] && "
    "[ ! -e /etc/containers/storage.conf.reemote-orig ]; then "
    "cp -p /etc/containers/storage.conf "
    "/etc/containers/storage.conf.reemote-orig; fi; "
    "cat > /etc/containers/storage.conf <<EOF\n"
    "[storage]\n"
    'driver = "vfs"\n'
    'graphroot = "/var/lib/reemote-podman-vfs"\n'
    'runroot = "/run/reemote-podman-vfs"\n'
    "EOF'"
)

# Restore the saved ``storage.conf`` and remove the isolated vfs graph/run roots.
# Harmless when the overlay module was usable and no fallback was written.
STORAGE_CONFIG_TEARDOWN_COMMAND = (
    "sh -c 'if [ -f /etc/containers/storage.conf.reemote-orig ]; then "
    "mv -f /etc/containers/storage.conf.reemote-orig /etc/containers/storage.conf; fi; "
    "rm -rf /var/lib/reemote-podman-vfs /run/reemote-podman-vfs'"
)

# Remove the provisioner's Alpine firewall drop-in (and the directory only when
# it is left empty). A no-op on the other families, which never write it.
ALPINE_FIREWALL_CLEANUP_COMMAND = (
    "sh -c 'rm -f "
    + ALPINE_FIREWALL_CONFIG_PATH
    + "; rmdir /etc/containers/containers.conf.d 2>/dev/null; true'"
)

# The reversal of the provisioner's overlay-module load (issue #131). Guarded
# on ``overlay`` being a *loaded module* rather than built into the kernel --
# ``/proc/modules`` only ever lists the former, and ``modprobe -r`` of a
# built-in or already-unloaded module errors. ``|| true`` keeps a refusal for a
# busy module (another workload on the shared demo host still has an overlay
# mount up) from failing the whole teardown: provisioning never touches that
# other workload's mounts, so it has no claim on unloading what backs them.
MODPROBE_REMOVE_OVERLAY_COMMAND = (
    "sh -c 'if grep -qw overlay /proc/modules; then modprobe -r overlay || true; fi'"
)

# The runtime storage podman creates on its first pull; not package payload, so
# package removal leaves it behind. The cleanup test guards on its existence. A
# purge does not unmount a still-attached container's overlay ``merged`` and
# ``shm`` mounts, so a bare ``rm -rf`` fails with "Device or resource busy"; the
# step first lazily (``umount -l``) detaches every mount rooted under the
# directory, deepest-first, and only then removes it.
STORAGE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/containers ]; then"
    " findmnt -rno TARGET | grep \"^/var/lib/containers/\""
    " | sort -r | xargs -r -n1 umount -l 2>/dev/null || true;"
    " rm -rf /var/lib/containers; fi;"
    " rm -rf /var/lib/reemote-podman-vfs /run/reemote-podman-vfs'"
)

_ESCALATED_FAMILIES = BECOME_METHODS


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
    """Build the parser shared by the podman examples for their inventory path."""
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
    """``op``/fact escalation meta-parameters for this family's tool.

    ``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine, whose demo
    image ships no sudo at all. An unknown family falls back to ``sudo``.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


async def gather_podman_fact(
    inventory: list[dict[str, Any]], fact: Any, *args: Any
) -> dict[str, Any]:
    """Gather one Podman fact per family with that family's escalator.

    Rootful Podman storage is root-owned, so every fact example reads it the
    same way the operations mutate it. The inventory is grouped by ``family``
    first because the escalator differs per family and ``gather_fact`` forwards
    one privilege keyword set to every host in its batch. Returns the mapping
    ``host name -> fact value``; connections are closed in ``finally``.
    """
    results: dict[str, Any] = {}
    for family in SUPPORTED_FAMILIES:
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in entries]
        try:
            results.update(
                await gather_fact(hosts, fact, *args, **privilege_kwargs(family))
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
    return results


def install_podman_apt(host: Host) -> Generator[OperationRequest]:
    """Install Podman and the Compose provider with ``apt.packages`` (Ubuntu).

    ``no_recommends=True`` keeps ``docker-compose-v2``'s recommended
    ``docker.io`` engine out of the transaction: Podman is the engine and the
    archive package ships only the Compose CLI plugin. ``apt.packages`` is
    idempotent on the ``AptPackages`` fact, and ``systemd.service`` starts and
    enables the ``podman.socket`` unit the Docker Compose provider connects
    to. Both write root-owned state, so both are flagged ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install podman and docker-compose-v2",
        packages=UBUNTU_PACKAGES,
        no_recommends=True,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Start and enable the Podman API socket",
        service="podman.socket",
        running=True,
        enabled=True,
        sudo=True,
    )


def remove_podman_apt(host: Host) -> Generator[OperationRequest]:
    """Stop the socket and purge Podman and the Compose provider (Ubuntu).

    The socket is stopped and disabled before the packages go, then
    ``present=False`` and ``purge=True`` drop both packages and their config
    trees; both requests are fact-gated and elevated because the unit and the
    dpkg database are root-owned.
    """
    yield op(
        systemd.service,
        name="Stop and disable the Podman API socket",
        service="podman.socket",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        apt.packages,
        name="Remove podman and docker-compose-v2",
        packages=UBUNTU_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def install_podman_dnf(host: Host) -> Generator[OperationRequest]:
    """Add Docker's channel and install Podman plus the Compose plugin (RedHat).

    The base repositories carry no Compose plugin, so ``dnf.repo`` adds the
    vendor's Enterprise Linux channel (idempotent on its repo-file fact),
    ``dnf.packages`` installs both RPMs (idempotent on the installed-packages
    fact; ``podman`` is already present on these hosts), and
    ``systemd.service`` starts and enables the ``podman.socket`` unit. All
    three write root-owned state, hence ``sudo=True``.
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
        name="Install podman and docker-compose-plugin",
        packages=REDHAT_PACKAGES,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Start and enable the Podman API socket",
        service="podman.socket",
        running=True,
        enabled=True,
        sudo=True,
    )


def remove_podman_dnf(host: Host) -> Generator[OperationRequest]:
    """Stop the socket, remove the packages and delete the repo (RedHat).

    The reverse of the install deploy: ``systemd.service`` stops and disables
    the socket, ``dnf.packages`` removes the podman RPM and the Compose plugin,
    and ``dnf.repo(present=False)`` deletes only this helper's own repository
    file. All three are fact-gated and elevated.
    """
    yield op(
        systemd.service,
        name="Stop and disable the Podman API socket",
        service="podman.socket",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Remove podman and docker-compose-plugin",
        packages=REDHAT_PACKAGES,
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


def install_podman_apk(host: Host) -> Generator[OperationRequest]:
    """Install Podman, nftables, the Compose provider and API service (Alpine).

    ``apk.packages`` is idempotent on ``ApkInstalledPackages`` and installs the
    apks; ``files.install`` writes the nftables firewall drop-in (idempotent on
    file content); ``openrc.service`` starts and enables the rootful ``podman``
    API service the Docker Compose provider connects to. Alpine ships no
    ``sudo`` at all, so every request is flagged ``doas=True``.
    """
    yield op(
        apk.packages,
        name="Install podman, nftables and docker-cli-compose",
        packages=ALPINE_PACKAGES,
        doas=True,
    )
    yield op(
        files.install,
        name="Select nftables as Podman's firewall driver",
        content=ALPINE_FIREWALL_CONFIG,
        dest=ALPINE_FIREWALL_CONFIG_PATH,
        mode="0644",
        doas=True,
    )
    yield op(
        openrc.service,
        name="Start and enable the Podman API service",
        service="podman",
        running=True,
        enabled=True,
        doas=True,
    )


def remove_podman_apk(host: Host) -> Generator[OperationRequest]:
    """Stop the API service and delete the Alpine apks (no ``sudo``).

    The reverse of the Alpine install: ``openrc.service`` stops and disables
    the ``podman`` API service first, then ``apk.packages(present=False)``
    removes ``podman``, ``nftables`` and ``docker-cli-compose``. Both requests
    are fact-gated and flagged ``doas=True`` because the demo Alpine host
    escalates through passwordless ``doas``.
    """
    yield op(
        openrc.service,
        name="Stop and disable the Podman API service",
        service="podman",
        running=False,
        enabled=False,
        doas=True,
    )
    yield op(
        apk.packages,
        name="Remove podman, nftables and docker-cli-compose",
        packages=ALPINE_PACKAGES,
        present=False,
        doas=True,
    )


# Each inventory family's provisioning/teardown deploy -- its package manager
# and its escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_podman_apt,
    "RedHat": install_podman_dnf,
    "Alpine": install_podman_apk,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_podman_apt,
    "RedHat": remove_podman_dnf,
    "Alpine": remove_podman_apk,
}


async def _run_shell(
    entries: list[dict[str, Any]], command: str, *, doas: bool
) -> None:
    """Fan one elevated ``Shell`` command out over one family group and check it.

    Seeding/unseeding writes under the root-owned ``/srv``, the overlay module
    load/unload talks to the kernel, and storage cleanup removes root-owned
    container state. Fresh ``Host`` objects are built and closed here,
    mirroring the other provisioners; a non-zero exit is raised as a
    ``CommandError`` naming the host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=command, sudo=not doas, doas=doas
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def provision_podman(inventory: list[dict[str, Any]]) -> None:
    """Install Podman, a Compose provider, usable storage and the demo contexts.

    One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have. Elevated ``Shell``
    passes then run over the provisioned families: :data:`STORAGE_SETUP_COMMAND`
    loads the kernel module Podman's default storage driver needs (falling back
    to ``vfs`` when the running kernel cannot load it, issue #131), and
    :data:`SEED_CONTEXTS_COMMAND` creates ``/srv/reemote-build`` and
    ``/srv/reemote-compose`` where they are absent. An unreachable host or a
    rejected escalation raises ``HostConnectionError`` / ``PrivilegeError``; a
    failed install, storage setup or seeding command raises ``CommandError``
    naming the host and the command.
    """
    provisioned: dict[str, list[dict[str, Any]]] = {}
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
            provisioned[family] = entries

    for family, entries in provisioned.items():
        doas = _ESCALATED_FAMILIES[family] == "doas"
        await _run_shell(entries, STORAGE_SETUP_COMMAND, doas=doas)
        await _run_shell(entries, SEED_CONTEXTS_COMMAND, doas=doas)


async def deprovision_podman(inventory: list[dict[str, Any]]) -> None:
    """Remove Podman, its Compose provider, seeded contexts, storage and overlay.

    The mirror of :func:`provision_podman`: group by ``family``, unseed the
    demo contexts, remove Alpine's firewall drop-in, restore any saved storage
    configuration and remove isolated vfs roots, ``run`` that family's service
    and package removal, clean Podman's runtime storage, then unload the
    overlay module the provisioner loaded -- every shell step elevated the way
    its provisioning twin was; an entry of an unknown family is left alone.
    Same error contract -- unreachable hosts and rejected escalations raise
    ``HostConnectionError`` / ``PrivilegeError``, a failing transaction or
    shell raises ``CommandError`` naming the host.
    """
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        doas = _ESCALATED_FAMILIES[family] == "doas"
        await _run_shell(entries, CONTEXT_CLEANUP_COMMAND, doas=doas)
        if family == "Alpine":
            await _run_shell(entries, ALPINE_FIREWALL_CLEANUP_COMMAND, doas=doas)
        await _run_shell(entries, STORAGE_CONFIG_TEARDOWN_COMMAND, doas=doas)
        await run(entries, deploy)
        await _run_shell(entries, STORAGE_CLEANUP_COMMAND, doas=doas)
        await _run_shell(entries, MODPROBE_REMOVE_OVERLAY_COMMAND, doas=doas)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether podman should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} podman on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_podman(inventory)
        else:
            await deprovision_podman(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== podman ready (podman build/compose/image/container/prune run) ==")
    else:
        print("== podman removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
