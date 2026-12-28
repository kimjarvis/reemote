# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Docker, Compose v2 and the demo Compose project.

This is the wave form of
``examples/modules/docker_compose_v2/provision_docker_compose_v2.py``. The
wave reads its per-host ``present`` flag from the resolved
:class:`DockerComposeV2ProvisionVars` role variables, records the host's
pre-provision storage and demo-project state with elevated shell hooks, then
yields the family's package, repository, file and service requests and seeds
the guarded demo project under ``/srv/app``. ``run_waves`` applies each request
before pulling the next, so the state snapshots land before the package
requests, the Alpine daemon config snapshot lands before its config write, and
the demo project is seeded after the packages are in place.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted. Ubuntu installs
the archive's ``docker.io``, ``docker-compose-v2`` and ``docker-buildx`` set;
RedHat adds the vendor's Enterprise Linux channel with ``dnf.repo`` and installs
the CE set; Alpine installs the ``docker`` meta-package plus the Compose and
Buildx CLI plugins and writes a minimal daemon configuration so the daemon can
start on the demo guests' virt kernel. Teardown takes the demo project down
while its files still exist, removes only the demo files this wave seeded,
quiesces the systemd socket units first, reverses the family's install, restores
or removes the Alpine daemon configuration, removes Docker storage only when
provisioning recorded that it was absent, and resets failed unit state.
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

#: The escalation tool per OS family for the elevated shell hooks: Ubuntu and
#: RedHat ship passwordless sudo, while a stock Alpine image ships only
#: passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

#: The Ubuntu archive package set: the Docker engine, the Compose v2 CLI plugin
#: and the Buildx plugin that ``docker compose build`` drives.
UBUNTU_DOCKER_COMPOSE_PACKAGES = ("docker.io", "docker-compose-v2", "docker-buildx")

#: The vendor's Enterprise Linux channel, spelled the way ``dnf.repo`` wants it:
#: a repository *name* it writes into ``/etc/yum.repos.d/<name>.repo`` plus the
#: fields of the single section for ``stable``. dnf -- not the shell, not this
#: file -- expands the ``$``-variables per host, keeping one constant valid
#: across releases. The id is this wave's own rather than the vendor's
#: ``docker-ce-stable`` so it never collides with a multi-section vendor file
#: another role downloads.
DNF_REPO_ID = "reemote-docker-ce"
DNF_REPO_BASEURL = (
    "https://download.docker.com/linux/centos/$releasever/$basearch/stable"
)
DNF_REPO_DESCRIPTION = "Docker CE Stable - $basearch"
DNF_REPO_GPGKEY = "https://download.docker.com/linux/centos/gpg"

#: The CE package set: the engine, its CLI, the runtime the engine needs, the
#: Compose v2 plugin and the Buildx plugin.
REDHAT_DOCKER_COMPOSE_PACKAGES = (
    "docker-ce",
    "docker-ce-cli",
    "containerd.io",
    "docker-compose-plugin",
    "docker-buildx-plugin",
)

#: The Alpine package set: the Docker meta-package (daemon, CLI, OpenRC script),
#: the Compose v2 CLI plugin and the Buildx plugin that compose build uses.
ALPINE_DOCKER_COMPOSE_PACKAGES = (
    "docker",
    "docker-cli-compose",
    "docker-cli-buildx",
)

#: The Alpine demo guests run a virt kernel without the overlay or netfilter
#: modules, so their Docker daemon cannot start with the defaults. This minimal
#: daemon configuration keeps the daemon usable for the Compose examples: no
#: iptables/ip6tables and no default bridge (the seeded services use host
#: networking) and the vfs storage driver.
ALPINE_DAEMON_CONFIG_PATH = "/etc/docker/daemon.json"
ALPINE_DAEMON_CONFIG = (
    "{\n"
    '  "iptables": false,\n'
    '  "ip6tables": false,\n'
    '  "bridge": "none",\n'
    '  "storage-driver": "vfs"\n'
    "}\n"
)

#: Bookkeeping state for teardown. The Alpine daemon state directory snapshots a
#: pre-existing daemon.json, whether /etc/docker pre-existed, and whether this
#: wave has already taken the snapshot. The storage state file records whether
#: /var/lib/docker existed before provisioning so teardown never deletes
#: pre-existing Docker storage. The project state directory records whether
#: /srv/app and each seeded demo file pre-existed so teardown removes only what
#: this wave created. All live under /var/lib so package removal cannot disturb
#: them.
ALPINE_DAEMON_STATE_DIR = "/var/lib/reemote-docker-compose-v2-daemon"
ALPINE_DAEMON_BACKUP_PATH = f"{ALPINE_DAEMON_STATE_DIR}/daemon.json"
ALPINE_DAEMON_KEEP_DIR_PATH = f"{ALPINE_DAEMON_STATE_DIR}/keep-dir"
ALPINE_DAEMON_MANAGED_PATH = f"{ALPINE_DAEMON_STATE_DIR}/managed"
STORAGE_STATE_PATH = "/var/lib/reemote-docker-compose-v2-storage"
PROJECT_STATE_DIR = "/var/lib/reemote-docker-compose-v2-project"

#: The demo Compose project the examples document as pre-existing. The name and
#: directory match their requests (project_directory="/srv/app",
#: project_name="app"). Both services use host networking so the project works
#: on the minimal Alpine daemon configuration as well as on the default daemons.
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

#: The demo project files, in the order the seed and cleanup shells manage them.
PROJECT_FILES = (
    "compose.yaml",
    "compose.prod.yaml",
    "compose.build.yaml",
    "manage.py",
    "Dockerfile.demo",
)

#: Snapshot Alpine's existing daemon config before the deploy writes it. The
#: managed marker makes repeated provisioning runs idempotent.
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

#: Restore the pre-existing Alpine config (or remove the wave-written one) and
#: clean up the snapshot state. Without a keep-dir marker the wave-created
#: /etc/docker is removed when it is empty.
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

#: Bring the demo project down while its files still exist, so no orphaned
#: container outlives teardown. Guarded on the seeded files and the docker
#: binary and scoped to the demo project name; the trailing ``true`` keeps the
#: step a no-op when the guard fails.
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

#: Record whether /srv/app and each demo file existed before seeding. The marker
#: is written once per provisioning cycle; teardown consults it so pre-existing
#: content is preserved.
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

#: Remove only the demo files this wave seeded (those without a keep marker)
#: and /srv/app only when it was created by this wave and is left empty.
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

#: One elevated seeding shell: mkdir the project directory, then a guarded
#: here-doc per file (``[ ! -e ]`` keeps any pre-existing content). The command
#: already lives inside the outer ``sh -c '...'`` elevation wrapper, so the
#: file bodies use no single quotes at all -- plain and double-quoted YAML
#: scalars only -- and they carry no ``$`` for the unquoted FILE delimiters to
#: expand.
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

#: Take both socket-activated systemd units down *before* the packages go, so
#: removing the package does not leave a live socket unit with no configuration
#: behind. The trailing ``true`` keeps the step a no-op on hosts without
#: systemd (Alpine) or without Docker.
SOCKET_QUIESCE_COMMAND = (
    "sh -c 'systemctl stop docker.service docker.socket 2>/dev/null; true'"
)

#: Record whether Docker's storage directory existed before provisioning. The
#: marker is written once per provisioning cycle; teardown consults it before
#: removing /var/lib/docker so pre-existing storage is preserved.
STORAGE_STATE_RECORD_COMMAND = (
    "sh -c 'if [ ! -f "
    + STORAGE_STATE_PATH
    + " ]; then if [ -d /var/lib/docker ]; then printf keep > "
    + STORAGE_STATE_PATH
    + " || exit 1; else printf remove > "
    + STORAGE_STATE_PATH
    + " || exit 1; fi; fi'"
)

#: Docker's image/build cache storage is not package payload, so package removal
#: leaves it behind. Only remove it when provisioning recorded that it did not
#: exist before; otherwise leave pre-existing storage alone.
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

#: Clear any failed state the removed units left behind, after a daemon-reload
#: has made systemd forget the purged unit files. Guarded so it is a no-op on
#: hosts without systemd or Docker.
UNIT_STATE_RESET_COMMAND = (
    "sh -c 'systemctl daemon-reload 2>/dev/null; "
    "systemctl reset-failed docker.service docker.socket 2>/dev/null; true'"
)


class DockerComposeV2ProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["docker_compose_v2.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether Docker, Compose v2 and the demo project should be present
    #: (``True``) or removed (``False``).
    present: bool = True


def _privilege(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's shell hooks."""
    return {BECOME_METHODS[family]: True}


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[DockerComposeV2ProvisionVars]) -> Deploy:
    """Install or remove Docker, Compose v2 and the demo project on supported hosts.

    Args:
        v: The wave's resolved variables, one
            :class:`DockerComposeV2ProvisionVars` per host
            (``resolve_vars(DockerComposeV2ProvisionVars,
            "docker_compose_v2.provision", inventory)``).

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
            result = yield act(
                Shell,
                command=STORAGE_STATE_RECORD_COMMAND,
                name="Record Docker storage state",
                **privilege,
            )
            _check(host, STORAGE_STATE_RECORD_COMMAND, result)
            result = yield act(
                Shell,
                command=PROJECT_STATE_RECORD_COMMAND,
                name="Record the demo project state",
                **privilege,
            )
            _check(host, PROJECT_STATE_RECORD_COMMAND, result)
            if family == "Ubuntu":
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
            else:
                result = yield act(
                    Shell,
                    command=ALPINE_DAEMON_BACKUP_COMMAND,
                    name="Snapshot the Alpine Docker daemon config",
                    doas=True,
                )
                _check(host, ALPINE_DAEMON_BACKUP_COMMAND, result)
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
            result = yield act(
                Shell,
                command=SEED_PROJECT_COMMAND,
                name="Seed the demo Compose project",
                **privilege,
            )
            _check(host, SEED_PROJECT_COMMAND, result)
            return

        result = yield act(
            Shell,
            command=PROJECT_DOWN_COMMAND,
            name="Stop the demo Compose project",
            **privilege,
        )
        _check(host, PROJECT_DOWN_COMMAND, result)
        result = yield act(
            Shell,
            command=PROJECT_CLEANUP_COMMAND,
            name="Remove the seeded demo project files",
            **privilege,
        )
        _check(host, PROJECT_CLEANUP_COMMAND, result)
        result = yield act(
            Shell,
            command=SOCKET_QUIESCE_COMMAND,
            name="Quiesce the Docker systemd units",
            **privilege,
        )
        _check(host, SOCKET_QUIESCE_COMMAND, result)
        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove Docker Engine, Compose v2 and Buildx",
                packages=UBUNTU_DOCKER_COMPOSE_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "RedHat":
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
        else:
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
            result = yield act(
                Shell,
                command=ALPINE_DAEMON_RESTORE_COMMAND,
                name="Restore the Alpine Docker daemon config",
                doas=True,
            )
            _check(host, ALPINE_DAEMON_RESTORE_COMMAND, result)
        result = yield act(
            Shell,
            command=STORAGE_CLEANUP_COMMAND,
            name="Clean up Docker storage recorded at provision time",
            **privilege,
        )
        _check(host, STORAGE_CLEANUP_COMMAND, result)
        result = yield act(
            Shell,
            command=UNIT_STATE_RESET_COMMAND,
            name="Reset Docker unit state",
            **privilege,
        )
        _check(host, UNIT_STATE_RESET_COMMAND, result)

    return deploy


__all__ = ["DockerComposeV2ProvisionVars", "provision"]
