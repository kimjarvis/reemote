# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision Docker Compose v2 (and the demo Compose project) on the demo hosts before the docker_compose_v2 examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under
``examples/modules/docker_compose_v2/``: the reemote ``docker_compose_v2``
namespace drives ``docker compose`` (v2), but never installs Docker, so on a
host without the binary every command exits 127 and the gather or operation
raises ``CommandNotFoundError``. The issue #112 sweep showed exactly that on
the Ubuntu roster -- Docker had never been installed (or had been removed by a
container suite's boundary teardown) -- so the examples install it themselves
instead of assuming the demo host still carries it.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y docker.io docker-compose-v2   # Ubuntu archive
    sudo dnf -y install https://download.docker.com/linux/centos/docker-ce.repo
    sudo dnf -y install docker-ce docker-ce-cli containerd.io docker-compose-plugin
    sudo systemctl enable --now docker                    # the daemon unit
    mkdir -p /srv/app                                     # the demo project
    ... /srv/app/compose.yaml                             # web + worker, healthy
    ... /srv/app/compose.prod.yaml                        # the production overlay
    ... /srv/app/manage.py                                # the migration stub

Two families are provisioned, one deploy each in :data:`PROVISIONERS`, and an
entry of any other family is left alone entirely. ``"Alpine"`` deliberately has
no table entry: its Docker ships as ``docker-cli``/``docker``/
``docker-cli-compose`` behind ``doas`` and an OpenRC unit rather than a systemd
one, and on both demo Alpine hosts the running kernel is older than the only
module tree on disk, so no module can be loaded at all until the host reboots.
An example provisioner does not reboot a shared host to get there, and the
suite's own ``SUPPORTED_FAMILIES`` filter already skips that family.

On Ubuntu the two packages come from the archive (the same choice the
``examples/articles/docker_compose_v2/bootstrap.py`` script makes), so no vendor
repository and no per-release codename logic is needed:
``docker-compose-v2`` *is* Compose v2, which is what the namespace drives.
Enterprise Linux carries no such pair -- a scoped ``dnf`` query on the demo
hosts offers only EPEL's ``podman-compose`` -- so the RedHat deploy authors the
vendor's ``centos/$releasever/$basearch/stable`` channel with ``dnf.repo`` under
:data:`DNF_REPO_ID` (the tree the docker role derives too, which both EL demo
hosts answer 200 for) and installs the CE set, whose ``docker-compose-plugin``
provides the same ``docker compose`` subcommand.

Installing the packages is not the same as being able to run the daemon, so the
RedHat hosts answer one read-only :data:`CAPABILITY_PROBES` question first:
dockerd programs its NAT rules through the kernel's ``xt_addrtype`` module, and
no package installs one. ``modprobe xt_addrtype`` exits 0 when the running
kernel can load it -- built in or available under ``/lib/modules`` -- and
non-zero only when the kernel truly lacks it, which is the EL10 altarch gap the
``examples/roles/docker.py`` demo gates on the same way: measured on the demo
roster, the AlmaLinux 10 kernel ships ``nf_tables`` but no ``xt_*`` module at
all, while the CentOS Stream 9 kernel carries the full set. A blocked host is
returned rather than raised, so an example skips it cleanly instead of failing
on a ``docker`` binary it was never given.

The package and service steps are real, idempotent operations on their facts:
a host that already runs Docker plans no change and sends nothing. The seeding
writes only where a file is absent, so an operator's own Compose project under
``/srv/app`` is never overwritten -- the directory is shared with the uv and
go examples, which is why seeding never removes or replaces anything else in
it. The seeded stack is what the examples document as pre-existing: a ``web``
service whose image carries the ``manage.py`` stub the service_exec example
"migrates", and a ``worker`` service the up_check example waits on; both carry
healthchecks so ``require_healthy=True`` converges instead of timing out.

The seeding action spells its own escalator (passwordless ``sudo``, what both
supported families use) and runs unprivileged apart from that word, so the
``cat`` redirections land as root in the root-owned ``/srv`` without leaking a
literal ``sudo`` anywhere else.

The module is importable
(``from provision_docker_compose_v2 import provision_docker_compose_v2``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/docker_compose_v2/provision_docker_compose_v2.py
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator, Mapping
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
    systemd,
    validate_inventory,
)

# The Ubuntu archive package pair: the Docker engine and the Compose v2 plugin. A
# module-level tuple so the request kwargs stay hashable and identical in the
# prepare and apply phases. The articles' bootstrap.py installs the same set.
UBUNTU_DOCKER_PACKAGES = ("docker.io", "docker-compose-v2")

# The vendor's Enterprise Linux channel, spelled the way ``dnf.repo`` wants it: a
# repository *name* it writes into ``/etc/yum.repos.d/<name>.repo`` plus the
# fields of the single section the vendor's own ``docker-ce.repo`` carries for
# ``stable``. ``dnf.repo`` leaves the two ``$``-variables alone, and it is dnf --
# not the shell, not this file -- that expands them per host
# (``10``/``x86_64`` on AlmaLinux 10, ``9``/``x86_64`` on CentOS Stream 9), which
# is what keeps one constant valid across releases.
#
# The id is this example's own rather than the vendor's ``docker-ce-stable``:
# ``src`` is both the file name and the section name, and the docker *role*
# downloads the vendor's multi-section ``docker-ce.repo`` -- whose first section
# is ``[docker-ce-stable]`` -- to hosts that have run its demo. Reusing that id
# would declare the same repository twice on such a host, and the teardown would
# not know which definition it was removing.
DNF_REPO_ID = "reemote-docker-ce"
DNF_REPO_BASEURL = (
    "https://download.docker.com/linux/centos/$releasever/$basearch/stable"
)
DNF_REPO_DESCRIPTION = "Docker CE Stable - $basearch"
DNF_REPO_GPGKEY = "https://download.docker.com/linux/centos/gpg"

# The CE package set: the engine, its CLI, the runtime the engine needs and the
# plugin that answers ``docker compose``. ``containerd.io`` and ``podman``
# coexist (unlike ``podman-docker``, which owns the ``docker`` alias), so
# provisioning installs alongside the container tools a host already has rather
# than replacing them -- the podman and buildx suites keep working.
REDHAT_DOCKER_PACKAGES = (
    "docker-ce",
    "docker-ce-cli",
    "containerd.io",
    "docker-compose-plugin",
)

# The demo Compose project the examples document as pre-existing. The name and
# directory match their requests (project_directory="/srv/app",
# project_name="app").
PROJECT_DIRECTORY = "/srv/app"

COMPOSE_YAML = """\
name: app
services:
  web:
    image: docker.io/library/python:3.12-alpine
    command: ["sleep", "infinity"]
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

MANAGE_PY = """\
import sys

print("demo manage.py invoked with:", *sys.argv[1:])
"""

# One elevated seeding shell: mkdir the project directory, then a guarded
# here-doc per file (``[ ! -e ]`` keeps any pre-existing content, including
# whatever the uv or go examples put beside it). The command already lives
# inside the outer ``sh -c '...'`` elevation wrapper, so the file bodies use no
# single quotes at all -- plain and double-quoted YAML scalars only -- and they
# carry no ``$`` for the unquoted FILE delimiters to expand.
SEED_PROJECT_COMMAND = (
    "sh -c 'set -e; "
    f"mkdir -p {PROJECT_DIRECTORY}; "
    f"if [ ! -e {PROJECT_DIRECTORY}/compose.yaml ]; then "
    f"cat > {PROJECT_DIRECTORY}/compose.yaml <<FILE\n{COMPOSE_YAML}FILE\nfi; "
    f"if [ ! -e {PROJECT_DIRECTORY}/compose.prod.yaml ]; then "
    f"cat > {PROJECT_DIRECTORY}/compose.prod.yaml <<FILE\n{COMPOSE_PROD_YAML}FILE\nfi; "
    f"if [ ! -e {PROJECT_DIRECTORY}/manage.py ]; then "
    f"cat > {PROJECT_DIRECTORY}/manage.py <<FILE\n{MANAGE_PY}FILE\nfi'"
)


def install_docker_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: install Docker and Compose v2 and make sure the daemon is up.

    A branch-free deploy yielding two requests, so the sequence is identical
    in the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact and ``systemd.service`` on the unit state, so a host
    that already runs Docker plans no change. Both write root-owned state, so
    both are ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install Docker Engine and the Compose plugin",
        packages=UBUNTU_DOCKER_PACKAGES,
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


def install_docker_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: add the vendor channel, install the CE set, start the daemon.

    The RedHat half of the same step, in the same three-request shape: no
    branching, so both deploy phases walk it identically. ``dnf.repo`` is
    idempotent on the ``DnfRepoFile`` fact it reads back, so a host that already
    carries the channel sends only the lines that differ; ``dnf.packages`` is
    idempotent on the installed-packages fact, and none of these four names is
    pinned, so no candidate version has to be resolved for the request to settle
    -- a demo host that already has ``containerd.io`` installs the other three.
    The repository file lands ahead of the transaction in the same deploy, which
    is what makes the four packages resolvable at all. All three write
    root-owned state -- the rpm database, ``/etc/yum.repos.d`` and the unit -- so
    all three are ``sudo=True``.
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
        name="Install Docker Engine and the Compose plugin",
        packages=REDHAT_DOCKER_PACKAGES,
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


# Each inventory family's install deploy. ``"Alpine"`` has no entry: the
# docker_compose_v2 examples skip that family, so nothing is installed on it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_docker_apt,
    "RedHat": install_docker_dnf,
}

# The one question the EL10 kernel gap makes worth asking before an install, and
# the exact probe the ``examples/roles/docker.py`` demo runs: a bare
# ``modprobe``, so the exit status *is* the verdict -- nothing here masks it with
# an ``|| echo``, and nothing is written but module state that resets itself.
DOCKER_MODULE_PROBE = "modprobe xt_addrtype"

# The per-family capability probes, run before that family's install deploy.
# Ubuntu has none: the missing-module gap is an Enterprise Linux kernel one (the
# EL10 altarch build), and probing a family that does not carry it would only add
# a connection and the chance of a false skip.
CAPABILITY_PROBES: dict[str, str] = {"RedHat": DOCKER_MODULE_PROBE}

# Stand-in reason for a blocked host that printed none: the exit status is the
# verdict, the text is only ever the detail. modprobe does write a ``FATAL`` line,
# but it writes it to stderr, so :func:`_check_capability` reads that first.
BLOCKED_REASON = (
    "the running kernel cannot load xt_addrtype, the netfilter module dockerd "
    "needs to program its NAT rules"
)


async def _check_capability(
    entries: list[dict[str, Any]], command: str
) -> dict[str, str]:
    """Fan ``command`` out over ``entries`` and return the hosts that answered no.

    A question rather than a mutation, so a non-zero exit is the expected answer
    and nothing is raised for it: each blocked host maps to the last non-empty
    line of its own stderr -- what ``modprobe`` writes as its ``FATAL`` reason --
    falling back to :data:`BLOCKED_REASON` when the host failed silently. Fresh
    ``Host`` objects, every connection closed in the ``finally`` so the probe
    never leaks a session; connection and privilege failures still raise, as they
    do for every ``gather_action``.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    blocked: dict[str, str] = {}
    for name, result in results.items():
        if result["exit_status"] == 0:
            continue
        lines = [
            line.strip()
            for line in (result["stderr"] or "").splitlines()
            if line.strip()
        ]
        blocked[name] = lines[-1] if lines else BLOCKED_REASON
    return blocked


def drop_blocked(
    inventory: list[dict[str, Any]], blocked: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Return the entries an example may drive, naming each skipped host and why.

    ``blocked`` is what :func:`provision_docker_compose_v2` returned. Each blocked
    host in ``inventory`` gets its own ``== Skipped (host): reason ==`` line -- the
    driver-side skip no ``SUPPORTED_FAMILIES`` guard can produce, because a family
    name cannot speak for one host's kernel -- and the survivors keep their
    inventory order. An empty ``blocked`` prints nothing and copies the inventory
    through.
    """
    if not blocked:
        return list(inventory)
    for entry in inventory:
        name = entry["host"]
        if name in blocked:
            print(f"== Skipped ({name}): {blocked[name]} ==")
    return [entry for entry in inventory if entry["host"] not in blocked]


async def _seed_project(entries: list[dict[str, Any]]) -> None:
    """Fan the guarded project-seeding shell out over the provisioned hosts.

    Elevated (``sudo``): the step writes under the root-owned ``/srv``, the same
    escalation both supported families carry, so one command serves either. Fresh
    ``Host`` objects are built and closed here, mirroring the other
    provisioners; a non-zero exit is raised as a ``CommandError`` naming the
    host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=SEED_PROJECT_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, SEED_PROJECT_COMMAND, result["exit_status"], result["stderr"]
            )


async def provision_docker_compose_v2(
    inventory: list[dict[str, Any]],
) -> dict[str, str]:
    """Install Docker and seed the demo project on every Ubuntu/RedHat host.

    The shared prerequisite the docker_compose_v2 examples await before their
    own gather or deploy. For each family present in the inventory the family's
    capability probe (:data:`CAPABILITY_PROBES`, RedHat only) runs first and a
    host whose kernel cannot load the module is set aside before any package is
    sent to it; the survivors get that family's deploy from
    :data:`PROVISIONERS`. Entries of an unknown family -- the Alpine host -- are
    left alone entirely, exactly like the ``SUPPORTED_FAMILIES`` filter every
    example applies. One elevated ``Shell`` pass then seeds ``/srv/app`` where
    its three files are absent, over every host that was installed on.

    Returns a mapping of every host the capability probe blocked to the reason
    its own probe gave -- empty when nothing was blocked. Pass it straight to
    :func:`drop_blocked`, which prints the skip lines and hands back the entries
    the example may drive. Provisioning itself prints nothing -- it is a pure
    helper; the caller owns the output.

    An unreachable host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failed install, service or seeding command raises
    ``CommandError`` naming the host and the command. A failed *capability probe*
    raises nothing -- it is a skip.
    """
    installed: list[dict[str, Any]] = []
    blocked: dict[str, str] = {}
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        # The capability probe goes first: a kernel that cannot load the module
        # dockerd needs would take the whole package set happily and then fail to
        # start the daemon, so it is asked before anything is installed.
        probe = CAPABILITY_PROBES.get(family)
        if probe:
            answers = await _check_capability(entries, probe)
            blocked.update(answers)
            entries = [
                entry for entry in entries if entry["host"] not in answers
            ]
            if not entries:
                continue
        await run(entries, deploy)
        installed.extend(entries)

    # The shared tail, and only on hosts that really have the daemon now.
    if installed:
        await _seed_project(installed)
    return blocked


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    provisioned = False
    for family in PROVISIONERS:
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if not hosts:
            continue
        provisioned = True
        print(
            f"== Provisioning docker_compose_v2 on the {family} hosts: "
            f"{', '.join(hosts)} =="
        )
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        blocked = await provision_docker_compose_v2(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if blocked:
        # Name the hosts the kernel probe set aside, in the same lines the
        # sibling examples print (see :func:`drop_blocked`).
        drop_blocked(inventory, blocked)

    print("== docker compose ready (docker compose v2 runs against /srv/app) ==")


if __name__ == "__main__":
    asyncio.run(main())
