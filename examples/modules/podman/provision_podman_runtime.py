# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision Podman (and the demo build/compose contexts) on the demo hosts before the podman examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/podman/``: the
reemote ``podman`` namespace drives the ``podman`` command line (``podman
build``, ``podman image``, ``podman ps``, ...) but never installs it, so on a
host without the binary every fact command exits 127 and the gather or
operation raises ``CommandNotFoundError``. The issue #112 sweep showed exactly
that across the whole roster -- podman had been removed again by a container
suite's boundary teardown -- so the examples install it themselves instead of
assuming the demo host still carries it.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y podman     # Ubuntu
    sudo dnf -y install podman         # RedHat
    doas apk add podman                # Alpine (which ships no sudo)

plus one elevated seeding step for the two target-side trees the operation
examples document as pre-existing::

    mkdir -p /srv/reemote-build /srv/reemote-compose
    ... /srv/reemote-build/Containerfile      # the ARG VERSION demo image
    ... /srv/reemote-compose/compose.yaml     # one detached sleep service

Each package step is a real, idempotent ``*.packages`` operation on its
family's installed-packages fact, so a host that already carries podman plans no
change and sends nothing. The seeding writes only where the file is absent, so
an operator's own context or Compose project under those paths is never
overwritten.

``provision_podman`` groups the inventory by ``family`` and drives only the
matching deploy, so no host is contacted by a package manager it does not have;
an entry of an unknown family is left alone entirely. The seeding action spells
its own escalator per family (``sudo`` on Ubuntu and RedHat, passwordless
``doas -n`` on Alpine) and runs unprivileged apart from that word, so ``mkdir``
in ``/srv`` and the guarded ``cat`` land as root without a literal ``sudo``
ever reaching an Alpine host.

The module is importable (``from provision_podman_runtime import provision_podman``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/podman/provision_podman_runtime.py

The basename is deliberately ``provision_podman_runtime.py`` rather than
``provision_podman.py``: the buildx example directory already owns that module
name, and the offline example harness imports every example in one process,
where a reused basename would resolve ``from ... import`` against the wrong
directory's cached helper.
"""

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
    gather_action,
    op,
    run,
    validate_inventory,
)

# The podman package name is identical on all three families; a module-level
# tuple so the request kwargs stay hashable and identical in the prepare and
# apply phases.
PODMAN_PACKAGES = ("podman",)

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


def install_podman_apt(host: Host) -> Generator[OperationRequest]:
    """Install Podman with ``apt.packages`` (Ubuntu).

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes the root-owned dpkg database, so ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install podman",
        packages=PODMAN_PACKAGES,
        sudo=True,
    )


def install_podman_dnf(host: Host) -> Generator[OperationRequest]:
    """Install Podman with ``dnf.packages`` (RedHat).

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, so a host that already has the RPM plans no
    change. The transaction writes the root-owned rpm database, hence
    ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install podman",
        packages=PODMAN_PACKAGES,
        sudo=True,
    )


def install_podman_apk(host: Host) -> Generator[OperationRequest]:
    """Install Podman with ``apk.packages`` (Alpine, which has no ``sudo``).

    Idempotent on ``ApkInstalledPackages``; the request is flagged ``doas=True``
    and the driver runs the passwordless ``doas -n apk add podman`` its doas
    config allows.
    """
    yield op(
        apk.packages,
        name="Install podman",
        packages=PODMAN_PACKAGES,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager and its
# escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_podman_apt,
    "RedHat": install_podman_dnf,
    "Alpine": install_podman_apk,
}

# The family each package deploy belongs to also decides the seeding
# escalator: the two sudo families share one shape, Alpine gets ``doas``.
_ESCALATED_FAMILIES = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


async def _seed_contexts(entries: list[dict[str, Any]], *, doas: bool) -> None:
    """Fan the guarded context-seeding shell out over one family group.

    Elevated (``sudo`` by default, ``doas`` when flagged): the step writes
    under the root-owned ``/srv``. Fresh ``Host`` objects are built and closed
    here, mirroring the other provisioners; a non-zero exit is raised as a
    ``CommandError`` naming the host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=SEED_CONTEXTS_COMMAND, sudo=not doas, doas=doas
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, SEED_CONTEXTS_COMMAND, result["exit_status"], result["stderr"]
            )


async def provision_podman(inventory: list[dict[str, Any]]) -> None:
    """Install Podman and seed the demo contexts on every supported host.

    The shared prerequisite the podman examples await before their own gather
    or deploy. One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have, and a family with
    no host in the inventory is skipped. A second elevated ``Shell`` pass then
    seeds ``/srv/reemote-build`` and ``/srv/reemote-compose`` where they are
    absent. Returns nothing and prints nothing -- it is a pure helper; the
    caller owns the output. An unreachable host or a rejected escalation
    raises ``HostConnectionError`` / ``PrivilegeError``; a failed install or
    seeding command raises ``CommandError`` naming the host and the command.
    """
    provisioned: dict[str, list[dict[str, Any]]] = {}
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
            provisioned[family] = entries

    for family, entries in provisioned.items():
        await _seed_contexts(entries, doas=_ESCALATED_FAMILIES[family] == "doas")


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
        print(f"== Provisioning podman on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_podman(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== podman ready (podman build/compose/image/container/prune run) ==")


if __name__ == "__main__":
    asyncio.run(main())
