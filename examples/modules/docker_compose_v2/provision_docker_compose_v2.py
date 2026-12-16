# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Docker Compose v2 and the demo Compose project.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``docker_compose_v2`` namespace drives ``docker compose`` (v2) and
deliberately installs neither Docker nor the Compose CLI plugin. All three
families reemote supports are covered -- Ubuntu through ``apt.packages`` under
``sudo``, RedHat through ``dnf.repo`` and ``dnf.packages`` under ``sudo``, and
Alpine through ``apk.packages`` under passwordless ``doas`` -- and the Docker
daemon is started and enabled with the family's init system (``systemd.service``
on Ubuntu and RedHat, ``openrc.service`` on Alpine).

The other example scripts in this directory assume Docker and Compose are
already present on their hosts and do not call this script to install them; they
only import utility functions such as :func:`inventory_parser` and
:func:`privilege_kwargs` from here. Run this script separately to provision the
hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions Docker
and the Compose CLI plugin and seeds the demo project under ``/srv/app``:

* Ubuntu installs ``docker.io``, ``docker-compose-v2`` and ``docker-buildx``
  from the archive. ``docker-compose-v2`` *is* Compose v2, and
  ``docker-buildx`` supplies the Buildx plugin that ``docker compose build``
  needs.
* RedHat adds the vendor's Enterprise Linux channel as
  ``/etc/yum.repos.d/reemote-docker-ce.repo`` with ``dnf.repo`` (the
  ``centos/$releasever/$basearch/stable`` tree, which dnf expands per host) and
  installs the CE set ``docker-ce``, ``docker-ce-cli``, ``containerd.io``,
  ``docker-compose-plugin`` and ``docker-buildx-plugin``. The base repositories
  carry no Docker packages.
* Alpine installs the ``docker`` meta-package plus ``docker-cli-compose`` and
  ``docker-cli-buildx``, and writes ``/etc/docker/daemon.json`` disabling
  iptables, ip6tables and the default bridge and selecting the vfs storage
  driver. Before writing that file the provisioner saves any pre-existing
  ``daemon.json`` in a state directory so teardown can restore it. The Alpine
  demo guests run a virt kernel without the overlay or netfilter modules, so
  the daemon cannot start with its defaults; the seeded Compose services use
  host networking instead.
* A guarded elevated shell then writes the demo project files under ``/srv/app``
  only where they are still absent, preserving an operator's own content: the
  ``web`` and ``worker`` services in ``compose.yaml`` (both healthy, host
  networked), the production overlay ``compose.prod.yaml``, the build overlay
  ``compose.build.yaml`` with its ``Dockerfile.demo``, and the ``manage.py``
  migration stub. The project name and directory match the requests the
  examples make (``project_directory="/srv/app"``, ``project_name="app"``).

``--present False`` (``-p False``, also accepted as ``-p=False``) takes the demo
project down while its files still exist, removes only the demo files this
helper seeded (and ``/srv/app`` only when it was created by this helper and is
left empty), and reverses the installations while preserving pre-existing host
files: the socket-activated systemd units are quiesced before the packages go,
Ubuntu purges ``docker.io``, ``docker-compose-v2`` and ``docker-buildx``,
RedHat removes the CE packages then the repository file, and Alpine stops and
disables the ``docker`` OpenRC service and removes its packages. A guarded
elevated shell then restores any pre-existing Alpine ``/etc/docker/daemon.json``
(or removes the helper-written config), removes Docker's ``/var/lib/docker``
storage only when that directory did not exist before provisioning, removes the
seeded-file bookkeeping, and resets failed unit state. Every operation request
is fact-gated, so a converged host plans no change and a second provisioning or
deprovisioning run is a no-op; the Alpine config, storage and project state
files are recorded once per provisioning cycle and removed on deprovision.

This script is responsible only for installing and uninstalling supporting
software, not for undoing every change made by the example scripts. Each
example snapshots and restores its own host changes -- bringing the project
down, removing the demo image it built and any pulled demo images that were
absent before the example ran, and closing its hosts -- so the shared demo
hosts come back as the sweep found them.

Provisioning is the reemote equivalent of::

    sudo apt-get install -y docker.io docker-compose-v2 docker-buildx  # Ubuntu
    sudo dnf install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin docker-buildx-plugin  # RedHat
    sudo systemctl enable --now docker                                  # Ubuntu and RedHat
    doas apk add docker docker-cli-compose docker-cli-buildx            # Alpine
    doas rc-update add docker default && doas rc-service docker start   # Alpine
    install -d /srv/app && install the guarded demo project files       # all

The module is both importable (``from provision_docker_compose_v2 import
provision_docker_compose_v2``) and a standalone program. Pass the inventory
file with ``--inventory`` (``-i``) and the desired state with ``--present``
(``-p``), for example::

    uv run python examples/modules/docker_compose_v2/provision_docker_compose_v2.py --inventory inventory.json --present True
    uv run python examples/modules/docker_compose_v2/provision_docker_compose_v2.py --inventory inventory.json --present False

The basename is directory-unique so a bare-name import from an example script
never resolves against another example directory's cached helper.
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

# Families the docker_compose_v2 examples cover. All three reemote families are
# supported; an inventory entry of any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: Ubuntu and RedHat ship passwordless sudo,
# while a stock Alpine image ships only passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The Ubuntu archive package set: the Docker engine, the Compose v2 CLI plugin
# and the Buildx plugin that ``docker compose build`` drives. A module-level
# tuple so request kwargs stay hashable.
UBUNTU_DOCKER_COMPOSE_PACKAGES = ("docker.io", "docker-compose-v2", "docker-buildx")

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

# The CE package set: the engine, its CLI, the runtime the engine needs, the
# Compose v2 plugin and the Buildx plugin.
REDHAT_DOCKER_COMPOSE_PACKAGES = (
    "docker-ce",
    "docker-ce-cli",
    "containerd.io",
    "docker-compose-plugin",
    "docker-buildx-plugin",
)

# The Alpine package set: the Docker meta-package (daemon, CLI, OpenRC script),
# the Compose v2 CLI plugin and the Buildx plugin that compose build uses.
ALPINE_DOCKER_COMPOSE_PACKAGES = (
    "docker",
    "docker-cli-compose",
    "docker-cli-buildx",
)

# The Alpine demo guests run a virt kernel without the overlay or netfilter
# modules, so their Docker daemon cannot start with the defaults. This minimal
# daemon configuration keeps the daemon usable for the Compose examples: no
# iptables/ip6tables and no default bridge (the seeded services use host
# networking) and the vfs storage driver.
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
# pre-existing Docker storage. The project state directory records whether
# /srv/app and each seeded demo file pre-existed so teardown removes only what
# this helper created. All live under /var/lib so package removal cannot
# disturb them.
ALPINE_DAEMON_STATE_DIR = "/var/lib/reemote-docker-compose-v2-daemon"
ALPINE_DAEMON_BACKUP_PATH = f"{ALPINE_DAEMON_STATE_DIR}/daemon.json"
ALPINE_DAEMON_KEEP_DIR_PATH = f"{ALPINE_DAEMON_STATE_DIR}/keep-dir"
ALPINE_DAEMON_MANAGED_PATH = f"{ALPINE_DAEMON_STATE_DIR}/managed"
STORAGE_STATE_PATH = "/var/lib/reemote-docker-compose-v2-storage"
PROJECT_STATE_DIR = "/var/lib/reemote-docker-compose-v2-project"

# The demo Compose project the examples document as pre-existing. The name and
# directory match their requests (project_directory="/srv/app",
# project_name="app"). Both services use host networking so the project works
# on the minimal Alpine daemon configuration as well as on the default daemons.
PROJECT_DIRECTORY = "/srv/app"

COMPOSE_YAML = """\
name: app
services:
  web:
    image: docker.io/library/python:3.12-alpine
    command: ["sleep", "infinity"]
    network_mode: host
    volumes:
      - ./manage.py:/app/manage.py:ro
    healthcheck:
      test: ["CMD", "python", "--version"]
      interval: 5s
      timeout: 3s
      retries: 12
  worker:
    image: docker.io/library/alpine:3.20
    command: ["sleep", "infinity"]
    network_mode: host
    healthcheck:
      test: ["CMD", "true"]
      interval: 5s
      timeout: 3s
      retries: 12
"""

COMPOSE_PROD_YAML = """\
services:
  web:
    environment:
      DJANGO_SETTINGS_MODULE: app.settings.production
"""

# The build overlay adds a service with a real build context so the pull/build
# examples and the compose example's build option have something to build.
# Compose tags it from the project and service names (app-builder).
COMPOSE_BUILD_YAML = """\
services:
  builder:
    build:
      context: .
      dockerfile: Dockerfile.demo
    command: ["sleep", "infinity"]
    network_mode: host
    healthcheck:
      test: ["CMD", "true"]
      interval: 5s
      timeout: 3s
      retries: 12
"""

DOCKERFILE_DEMO = """\
FROM docker.io/library/alpine:3.20
CMD ["sleep", "infinity"]
"""

MANAGE_PY = """\
import sys

print("demo manage.py invoked with:", *sys.argv[1:])
"""

# The demo project files, in the order the seed and cleanup shells manage them.
PROJECT_FILES = (
    "compose.yaml",
    "compose.prod.yaml",
    "compose.build.yaml",
    "manage.py",
    "Dockerfile.demo",
)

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

# Bring the demo project down while its files still exist, so no orphaned
# container outlives teardown. Guarded on the seeded files and the docker
# binary and scoped to the demo project name; the trailing ``true`` keeps the
# step a no-op when the guard fails.
PROJECT_DOWN_COMMAND = (
    "sh -c 'if [ -e "
    + PROJECT_DIRECTORY
    + "/compose.yaml ] && [ -e "
    + PROJECT_DIRECTORY
    + "/compose.prod.yaml ] && [ -e "
    + PROJECT_DIRECTORY
    + "/compose.build.yaml ] && command -v docker >/dev/null 2>&1; then "
    + "docker compose --project-directory "
    + PROJECT_DIRECTORY
    + " --project-name app -f "
    + PROJECT_DIRECTORY
    + "/compose.yaml -f "
    + PROJECT_DIRECTORY
    + "/compose.prod.yaml -f "
    + PROJECT_DIRECTORY
    + "/compose.build.yaml down --remove-orphans; fi; true'"
)

# Record whether /srv/app and each demo file existed before seeding. The marker
# is written once per provisioning cycle; teardown consults it so pre-existing
# content is preserved.
PROJECT_STATE_RECORD_COMMAND = (
    "sh -c 'state="
    + PROJECT_STATE_DIR
    + "; if [ ! -f \"$state/managed\" ]; then "
    + "mkdir -p \"$state\" || exit 1; "
    + "if [ -d "
    + PROJECT_DIRECTORY
    + " ]; then : > \"$state/keep-dir\" || exit 1; fi; "
    + "for f in "
    + " ".join(PROJECT_FILES)
    + "; do if [ -e "
    + PROJECT_DIRECTORY
    + "/\"$f\" ]; then : > \"$state/keep-$f\" || exit 1; fi; done; "
    + ": > \"$state/managed\" || exit 1; fi'"
)

# Remove only the demo files this helper seeded (those without a keep marker)
# and /srv/app only when it was created by this helper and is left empty.
PROJECT_CLEANUP_COMMAND = (
    "sh -c 'state="
    + PROJECT_STATE_DIR
    + "; if [ -f \"$state/managed\" ]; then "
    + "for f in "
    + " ".join(PROJECT_FILES)
    + "; do if [ ! -e \"$state/keep-$f\" ]; then rm -f "
    + PROJECT_DIRECTORY
    + "/\"$f\" || exit 1; fi; done; "
    + "if [ ! -e \"$state/keep-dir\" ]; then rmdir "
    + PROJECT_DIRECTORY
    + " 2>/dev/null || true; fi; "
    + "rm -rf \"$state\" || exit 1; fi'"
)

# One elevated seeding shell: mkdir the project directory, then a guarded
# here-doc per file (``[ ! -e ]`` keeps any pre-existing content). The command
# already lives inside the outer ``sh -c '...'`` elevation wrapper, so the
# file bodies use no single quotes at all -- plain and double-quoted YAML
# scalars only -- and they carry no ``$`` for the unquoted FILE delimiters to
# expand.
SEED_PROJECT_COMMAND = (
    "sh -c 'set -e; "
    f"mkdir -p {PROJECT_DIRECTORY}; "
    f"if [ ! -e {PROJECT_DIRECTORY}/compose.yaml ]; then "
    f"cat > {PROJECT_DIRECTORY}/compose.yaml <<FILE\n{COMPOSE_YAML}FILE\nfi; "
    f"if [ ! -e {PROJECT_DIRECTORY}/compose.prod.yaml ]; then "
    f"cat > {PROJECT_DIRECTORY}/compose.prod.yaml <<FILE\n{COMPOSE_PROD_YAML}FILE\nfi; "
    f"if [ ! -e {PROJECT_DIRECTORY}/compose.build.yaml ]; then "
    f"cat > {PROJECT_DIRECTORY}/compose.build.yaml <<FILE\n{COMPOSE_BUILD_YAML}FILE\nfi; "
    f"if [ ! -e {PROJECT_DIRECTORY}/manage.py ]; then "
    f"cat > {PROJECT_DIRECTORY}/manage.py <<FILE\n{MANAGE_PY}FILE\nfi; "
    f"if [ ! -e {PROJECT_DIRECTORY}/Dockerfile.demo ]; then "
    f"cat > {PROJECT_DIRECTORY}/Dockerfile.demo <<FILE\n{DOCKERFILE_DEMO}FILE\nfi'"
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
    """Build the parser shared by the Compose examples for their inventory path."""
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


def install_docker_compose_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install Docker, Compose v2 and Buildx on Ubuntu with ``apt.packages``.

    The Ubuntu half. ``apt.packages`` is idempotent on the ``AptPackages``
    fact: a host that already has all three packages plans no change.
    Installing writes the root-owned dpkg database, and the daemon request
    writes the unit state, so both are flagged ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install Docker Engine, Compose v2 and Buildx",
        packages=UBUNTU_DOCKER_COMPOSE_PACKAGES,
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


def install_docker_compose_redhat(host: Host) -> Generator[OperationRequest]:
    """Add the vendor channel, install the CE set and start the daemon.

    The RedHat half, as ordered requests in one branch-free deploy so the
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
        name="Install Docker Engine, Compose v2 and Buildx",
        packages=REDHAT_DOCKER_COMPOSE_PACKAGES,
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


def install_docker_compose_alpine(host: Host) -> Generator[OperationRequest]:
    """Install Docker and Compose and start the OpenRC daemon on Alpine.

    The Alpine half. ``apk.packages`` is idempotent on the
    ``ApkInstalledPackages`` fact, ``files.install`` on the daemon config
    content, and ``openrc.service`` on the OpenRC service and runlevel facts.
    Before this deploy runs, :func:`provision_docker_compose_v2` snapshots any
    pre-existing ``/etc/docker/daemon.json`` so teardown can restore it. All
    three requests write root-owned state, so all three are flagged
    ``doas=True``: a stock Alpine image has no ``sudo``, and the driver runs the
    passwordless ``doas -n`` commands its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install Docker, Compose v2 and Buildx",
        packages=ALPINE_DOCKER_COMPOSE_PACKAGES,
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


def remove_docker_compose_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Uninstall Docker, Compose v2 and Buildx on Ubuntu with ``apt.packages``.

    The Ubuntu deprovisioning half. ``present=False`` and ``purge=True`` drop
    the packages and their config trees; the request is fact-gated on
    ``AptPackages`` and writes the root-owned dpkg database, so it is flagged
    ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Remove Docker Engine, Compose v2 and Buildx",
        packages=UBUNTU_DOCKER_COMPOSE_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_docker_compose_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove the CE packages, then the repository file, on RedHat.

    The RedHat deprovisioning half. The CE packages go first (their scriptlets
    stop the daemon on the way out), then ``dnf.repo(present=False)`` deletes
    only this helper's own ``reemote-docker-ce.repo`` file, leaving any vendor
    multi-section file alone. Both are fact-gated and elevated.
    """
    yield op(
        dnf.packages,
        name="Remove Docker Engine, Compose v2 and Buildx",
        packages=REDHAT_DOCKER_COMPOSE_PACKAGES,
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


def remove_docker_compose_alpine(host: Host) -> Generator[OperationRequest]:
    """Stop the OpenRC daemon, then remove the Alpine packages.

    The Alpine deprovisioning half, in reverse order of installation: the
    ``docker`` OpenRC service is stopped and disabled first, then
    ``docker-cli-buildx``, ``docker-cli-compose`` and ``docker`` are removed.
    Both requests are fact-gated and flagged ``doas=True``. After this deploy,
    an elevated ``Shell`` action restores any pre-existing
    ``/etc/docker/daemon.json`` (or removes the config this helper wrote).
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
        name="Remove Docker, Compose v2 and Buildx",
        packages=ALPINE_DOCKER_COMPOSE_PACKAGES,
        present=False,
        doas=True,
    )


# Each supported family's provisioning and deprovisioning deploy -- its package
# manager, elevated with sudo on Ubuntu/RedHat and passwordless doas on Alpine.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_docker_compose_ubuntu,
    "RedHat": install_docker_compose_redhat,
    "Alpine": install_docker_compose_alpine,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_docker_compose_ubuntu,
    "RedHat": remove_docker_compose_redhat,
    "Alpine": remove_docker_compose_alpine,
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


async def provision_docker_compose_v2(inventory: list[dict[str, Any]]) -> None:
    """Install Docker and Compose v2 and seed the demo project on all hosts.

    Records pre-existing storage, Alpine daemon-config and project-file state
    with elevated shell hooks, runs one deploy per family from
    :data:`PROVISIONERS`, then seeds the guarded demo project files under
    ``/srv/app``. The inventory is grouped by ``family`` first, so no host is
    contacted by a package manager it does not have, and an entry of an unknown
    family is left alone entirely. Returns nothing and prints nothing -- the
    caller owns the output. Each ``run`` drives its deploy to completion over
    the real SSH transport and closes the hosts it opened.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in PROVISIONERS
    ]
    if not supported:
        return
    await _run_shell(supported, STORAGE_STATE_RECORD_COMMAND)
    await _run_shell(supported, PROJECT_STATE_RECORD_COMMAND)
    alpine = [entry for entry in supported if entry.get("family") == "Alpine"]
    if alpine:
        await _run_shell(alpine, ALPINE_DAEMON_BACKUP_COMMAND)
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
    await _run_shell(supported, SEED_PROJECT_COMMAND)


async def deprovision_docker_compose_v2(inventory: list[dict[str, Any]]) -> None:
    """Take the demo project down, then remove Docker and its helper state.

    The mirror of :func:`provision_docker_compose_v2`: take the demo project
    down while its files still exist, remove the seeded project files this
    helper created, quiesce the systemd socket units, ``run`` each family's
    removal deploy from :data:`DEPROVISIONERS` (stopping the Alpine OpenRC
    service before its packages go), restore or remove the Alpine daemon config
    recorded at provision time, remove Docker's ``/var/lib/docker`` storage
    only when provisioning recorded that it did not exist before, and reset
    failed unit state. Unknown families are left alone. Same error contract:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing transaction or
    shell step.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in DEPROVISIONERS
    ]
    if not supported:
        return
    await _run_shell(supported, PROJECT_DOWN_COMMAND)
    await _run_shell(supported, PROJECT_CLEANUP_COMMAND)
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
        help="whether docker compose should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} "
        f"docker_compose_v2 on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_docker_compose_v2(inventory)
        else:
            await deprovision_docker_compose_v2(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message --
        # no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== docker compose ready (docker compose v2 runs against /srv/app) =="
        )
    else:
        print(
            "== docker compose removed (Docker, Compose, helper files and "
            "the demo project removed) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
