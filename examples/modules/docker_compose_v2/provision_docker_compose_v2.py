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
    sudo systemctl enable --now docker                    # the daemon unit
    mkdir -p /srv/app                                     # the demo project
    ... /srv/app/compose.yaml                             # web + worker, healthy
    ... /srv/app/compose.prod.yaml                        # the production overlay
    ... /srv/app/manage.py                                # the migration stub

The suite is deliberately Ubuntu-only: every example filters its inventory to
``family == "Ubuntu"`` first (``SUPPORTED_FAMILIES``), and this helper follows
the same rule -- an entry of any other family is left alone entirely. The two
packages come from the Ubuntu archive (the same choice the
``examples/articles/docker_compose_v2/bootstrap.py`` script makes), so no
vendor repository and no per-release codename logic is needed:
``docker-compose-v2`` *is* Compose v2, which is what the namespace drives.

The package and service steps are real, idempotent operations on their facts:
a host that already runs Docker plans no change and sends nothing. The seeding
writes only where a file is absent, so an operator's own Compose project under
``/srv/app`` is never overwritten -- the directory is shared with the uv and
go examples, which is why seeding never removes or replaces anything else in
it. The seeded stack is what the examples document as pre-existing: a ``web``
service whose image carries the ``manage.py`` stub the service_exec example
"migrates", and a ``worker`` service the up_check example waits on; both carry
healthchecks so ``require_healthy=True`` converges instead of timing out.

The seeding action spells its own escalator (passwordless ``sudo``, the only
family this suite touches) and runs unprivileged apart from that word, so the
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
    apt,
    gather_action,
    op,
    run,
    systemd,
    validate_inventory,
)

# The archive package pair: the Docker engine and the Compose v2 plugin. A
# module-level tuple so the request kwargs stay hashable and identical in the
# prepare and apply phases. The articles' bootstrap.py installs the same set.
DOCKER_PACKAGES = ("docker.io", "docker-compose-v2")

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


def install_docker(host: Host) -> Generator[OperationRequest]:
    """Install Docker and Compose v2 and make sure the daemon is up.

    A branch-free deploy yielding two requests, so the sequence is identical
    in the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact and ``systemd.service`` on the unit state, so a host
    that already runs Docker plans no change. Both write root-owned state, so
    both are ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install Docker Engine and the Compose plugin",
        packages=DOCKER_PACKAGES,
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


async def _seed_project(entries: list[dict[str, Any]]) -> None:
    """Fan the guarded project-seeding shell out over the Ubuntu hosts.

    Elevated (``sudo``): the step writes under the root-owned ``/srv``. Fresh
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


async def provision_docker_compose_v2(inventory: list[dict[str, Any]]) -> None:
    """Install Docker and seed the demo project on every Ubuntu host.

    The shared prerequisite the docker_compose_v2 examples await before their
    own gather or deploy. Entries of any other family are skipped -- the suite
    is Ubuntu-only, exactly like the ``SUPPORTED_FAMILIES`` filter every
    example applies. One ``run`` installs the packages and gates the daemon,
    then one elevated ``Shell`` pass seeds ``/srv/app`` where its three files
    are absent. Returns nothing and prints nothing -- it is a pure helper; the
    caller owns the output. An unreachable host or a rejected escalation
    raises ``HostConnectionError`` / ``PrivilegeError``; a failed install,
    service or seeding command raises ``CommandError`` naming the host and the
    command.
    """
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        return
    await run(entries, install_docker)
    await _seed_project(entries)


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

    hosts = [entry["host"] for entry in inventory if entry.get("family") == "Ubuntu"]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu' family; nothing to provision =="
        )
        return

    print(f"== Provisioning docker_compose_v2 on the Ubuntu hosts: {', '.join(hosts)} ==")
    try:
        await provision_docker_compose_v2(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== docker compose ready (docker compose v2 runs against /srv/app) ==")


if __name__ == "__main__":
    asyncio.run(main())
