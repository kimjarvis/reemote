# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Podman, a Compose provider and the demo contexts.

This is the wave form of
``examples/modules/podman/provision_podman_runtime.py``. The wave reads its
per-host ``present`` flag from the resolved :class:`PodmanProvisionVars` role
variables, yields the family's package, repository, file and service requests,
then runs the elevated storage-setup and demo-context seeding shells. ``run_waves``
applies each request before pulling the next, so the package steps land before
the storage and seeding shells.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted. Ubuntu installs
the ``podman`` and ``docker-compose-v2`` debs plus the ``podman.socket`` unit;
RedHat adds Docker's Enterprise Linux channel with ``dnf.repo``, installs
``podman`` and ``docker-compose-plugin`` plus the socket unit; Alpine installs
``podman``, ``nftables`` and ``docker-cli-compose``, writes the nftables
firewall drop-in and enables the rootful ``podman`` OpenRC service. Teardown
removes only the seeded demo contexts, the Alpine drop-in, the family's service
and packages (plus the RedHat repository), restores any saved storage
configuration, removes Podman's runtime storage and unloads the overlay module.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, dnf, files, openrc, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The escalation tool per OS family: rootful Podman writes root-owned storage
#: and the Alpine demo image ships no ``sudo`` at all (only passwordless doas).
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

#: Package sets per family. Each family adds its own Docker Compose v2 provider
#: -- the binary Podman's ``podman compose`` hands ``--project-directory`` to --
#: and Alpine adds the nftables backend it needs for netavark.
UBUNTU_PACKAGES = ("podman", "docker-compose-v2", "netavark", "aardvark-dns")
REDHAT_PACKAGES = ("podman", "docker-compose-plugin")
ALPINE_PACKAGES = ("podman", "nftables", "docker-cli-compose")

#: The vendor's Enterprise Linux channel for RedHat's Compose plugin, spelled
#: the way ``dnf.repo`` wants it (dnf expands the ``$`` variables per host). The
#: id is this wave's own rather than the vendor's ``docker-ce-stable`` so it
#: never collides with a multi-section vendor file another role downloads. This
#: is the shared Docker CE repo definition reused by ``buildx`` and
#: ``docker_compose_v2`` so all three waves write one RedHat section.
DNF_REPO_ID = "reemote-podman-docker-ce"
DNF_REPO_BASEURL = (
    "https://download.docker.com/linux/centos/$releasever/$basearch/stable"
)
DNF_REPO_DESCRIPTION = "Docker CE Stable - $basearch"
DNF_REPO_GPGKEY = "https://download.docker.com/linux/centos/gpg"

#: Alpine ships nftables but netavark's automatic firewall driver detection
#: still looks for the absent iptables binary, so a drop-in selects nftables
#: explicitly. The drop-in is this wave's own file and teardown removes it.
ALPINE_FIREWALL_CONFIG = '[network]\nfirewall_driver = "nftables"\n'
ALPINE_FIREWALL_CONFIG_PATH = (
    "/etc/containers/containers.conf.d/reemote-podman-nftables.conf"
)

#: The two target-side trees the operation examples reference: podman.build
#: builds from /srv/reemote-build with a VERSION build arg, and podman.compose
#: brings /srv/reemote-compose up detached. Both files are written only when
#: absent, so the step is idempotent and never clobbers an operator's own tree.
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

#: One elevated seeding shell: mkdir the two contexts, then a guarded here-doc
#: per file (``[ ! -e ]`` keeps any pre-existing content). The command already
#: lives inside the outer ``sh -c '...'`` elevation wrapper, so its bodies use
#: no single quotes at all: an *unquoted* FILE delimiter with the one ``$``
#: pre-escaped (``\\$VERSION``) keeps the Containerfile's literal text, and the
#: ``>`` redirections and ``sleep`` arguments need no quoting.
SEED_CONTEXTS_COMMAND = (
    "sh -c 'set -e; "
    f"mkdir -p {BUILD_CONTEXT_DIR} {COMPOSE_CONTEXT_DIR}; "
    f"if [ ! -e {BUILD_CONTEXT_DIR}/Containerfile ]; then "
    f"cat > {BUILD_CONTEXT_DIR}/Containerfile <<FILE\n{CONTAINERFILE}FILE\nfi; "
    f"if [ ! -e {COMPOSE_CONTEXT_DIR}/compose.yaml ]; then "
    f"cat > {COMPOSE_CONTEXT_DIR}/compose.yaml <<FILE\n{COMPOSE_FILE}FILE\nfi'"
)

#: The unseed of the two demo contexts, mirroring the seeding step's privilege:
#: elevated, because the wave wrote root-owned files under the root-owned
#: ``/srv``, and carried by its own ``sh -c`` so the whole compound command
#: lands inside one escalation. It removes exactly the files the wave wrote,
#: then rmdir's the trees (and /srv itself) only when they are left empty --
#: rmdir cannot remove a non-empty directory, so an operator's own build or
#: Compose project survives. The trailing ``true`` keeps the step a no-op when
#: a path was never created.
CONTEXT_CLEANUP_COMMAND = (
    "sh -c 'rm -f /srv/reemote-build/Containerfile /srv/reemote-compose/compose.yaml; "
    "rmdir /srv/reemote-build /srv/reemote-compose /srv 2>/dev/null; true'"
)

#: Make sure Podman has a storage driver it can use (see issue #131).
#: ``/proc/filesystems`` already lists ``overlay`` once it is usable -- whether
#: the running kernel just loaded the module or built it in -- so the command
#: only tries ``modprobe`` when it is genuinely missing. If overlay still is not
#: available (an Alpine host whose running kernel predates the installed
#: ``linux-virt`` modules), select the ``vfs`` driver under an isolated graph
#: root instead of failing every podman command. Any pre-existing
#: ``storage.conf`` is saved for the teardown half; the fallback never touches
#: an operator's existing container storage.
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

#: Restore the saved ``storage.conf`` and remove the isolated vfs graph/run
#: roots. Harmless when the overlay module was usable and no fallback was
#: written.
STORAGE_CONFIG_TEARDOWN_COMMAND = (
    "sh -c 'if [ -f /etc/containers/storage.conf.reemote-orig ]; then "
    "mv -f /etc/containers/storage.conf.reemote-orig /etc/containers/storage.conf; fi; "
    "rm -rf /var/lib/reemote-podman-vfs /run/reemote-podman-vfs'"
)

#: Remove the wave's Alpine firewall drop-in (and the directory only when it is
#: left empty). A no-op on the other families, which never write it.
ALPINE_FIREWALL_CLEANUP_COMMAND = (
    "sh -c 'rm -f "
    + ALPINE_FIREWALL_CONFIG_PATH
    + "; rmdir /etc/containers/containers.conf.d 2>/dev/null; true'"
)

#: The reversal of the wave's overlay-module load (issue #131). Guarded on
#: ``overlay`` being a *loaded module* rather than built into the kernel --
#: ``/proc/modules`` only ever lists the former, and ``modprobe -r`` of a
#: built-in or already-unloaded module errors. ``|| true`` keeps a refusal for a
#: busy module (another workload on the shared demo host still has an overlay
#: mount up) from failing the whole teardown: provisioning never touches that
#: other workload's mounts, so it has no claim on unloading what backs them.
MODPROBE_REMOVE_OVERLAY_COMMAND = (
    "sh -c 'if grep -qw overlay /proc/modules; then modprobe -r overlay || true; fi'"
)

#: The runtime storage podman creates on its first pull; not package payload,
#: so package removal leaves it behind. A purge does not unmount a
#: still-attached container's overlay ``merged`` and ``shm`` mounts, so a bare
#: ``rm -rf`` fails with "Device or resource busy"; the step first lazily
#: (``umount -l``) detaches every mount rooted under the directory,
#: deepest-first, and only then removes it.
STORAGE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/containers ]; then"
    " findmnt -rno TARGET | grep \"^/var/lib/containers/\""
    " | sort -r | xargs -r -n1 umount -l 2>/dev/null || true;"
    " rm -rf /var/lib/containers; fi;"
    " rm -rf /var/lib/reemote-podman-vfs /run/reemote-podman-vfs'"
)


class PodmanProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["podman.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether Podman should be installed (``True``) or removed (``False``).
    present: bool = True


def _privilege(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's shell steps."""
    return {BECOME_METHODS[family]: True}


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[PodmanProvisionVars]) -> Deploy:
    """Install or remove Podman and its prerequisites on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`PodmanProvisionVars` per
            host (``resolve_vars(PodmanProvisionVars, "podman.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        privilege = _privilege(family)
        if hv.present:
            if family == "Ubuntu":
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
            elif family == "RedHat":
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
            else:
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
            result = yield act(
                Shell,
                command=STORAGE_SETUP_COMMAND,
                name="Set up the Podman storage driver",
                **privilege,
            )
            _check(host, STORAGE_SETUP_COMMAND, result)
            result = yield act(
                Shell,
                command=SEED_CONTEXTS_COMMAND,
                name="Seed the demo Podman contexts",
                **privilege,
            )
            _check(host, SEED_CONTEXTS_COMMAND, result)
            return

        result = yield act(
            Shell,
            command=CONTEXT_CLEANUP_COMMAND,
            name="Remove the seeded demo Podman contexts",
            **privilege,
        )
        _check(host, CONTEXT_CLEANUP_COMMAND, result)
        if family == "Alpine":
            result = yield act(
                Shell,
                command=ALPINE_FIREWALL_CLEANUP_COMMAND,
                name="Remove the Alpine firewall drop-in",
                **privilege,
            )
            _check(host, ALPINE_FIREWALL_CLEANUP_COMMAND, result)
        result = yield act(
            Shell,
            command=STORAGE_CONFIG_TEARDOWN_COMMAND,
            name="Restore the saved storage configuration",
            **privilege,
        )
        _check(host, STORAGE_CONFIG_TEARDOWN_COMMAND, result)
        if family == "Ubuntu":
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
        elif family == "RedHat":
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
        else:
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
        result = yield act(
            Shell,
            command=STORAGE_CLEANUP_COMMAND,
            name="Clean up Podman runtime storage",
            **privilege,
        )
        _check(host, STORAGE_CLEANUP_COMMAND, result)
        result = yield act(
            Shell,
            command=MODPROBE_REMOVE_OVERLAY_COMMAND,
            name="Unload the overlay kernel module",
            **privilege,
        )
        _check(host, MODPROBE_REMOVE_OVERLAY_COMMAND, result)

    return deploy


__all__ = ["PodmanProvisionVars", "provision"]
