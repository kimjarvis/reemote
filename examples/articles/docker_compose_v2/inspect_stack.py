# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Validate staged configuration and inspect container IDs without changing the stack.

A freshly reprovisioned host may ship no Docker, so the script first awaits
the sibling ``provision_docker_compose_v2`` -- which runs the docker role (the
vendor CE set on Ubuntu and RedHat hosts) and sets aside any RedHat host whose
kernel cannot load ``xt_addrtype`` -- and then inspects only the surviving
hosts, seeding nothing outside the article's own project.

Run it with::

    uv run python examples/articles/docker_compose_v2/inspect_stack.py
"""

import asyncio
import hashlib
import importlib.util
import shlex
import sys
from pathlib import Path

from reemote import Host, Shell, docker_compose_v2, gather_action, gather_fact

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from compose_article_common import (
    COMPOSE_FILES,
    INVENTORY,
    PROJECT_DIRECTORY,
    PROJECT_NAME,
    parse_args,
)

# The sibling ``provision_docker_compose_v2.py`` shares its basename with the
# modules suite's provisioning helper of that name, so a bare ``import`` would
# bind whichever of the two a same-process import (the offline example
# harness) cached first. Load this directory's file explicitly, under its own
# module name; the helper is unchanged, only its resolution is.
_SPEC = importlib.util.spec_from_file_location(
    "compose_article_provision", _HERE / "provision_docker_compose_v2.py"
)
assert _SPEC is not None and _SPEC.loader is not None
_provision = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_provision)
print_skips = _provision.print_skips
provision_docker_compose_v2 = _provision.provision_docker_compose_v2

COMPOSE_PREFIX = shlex.join(
    (
        "docker",
        "compose",
        "--project-directory",
        PROJECT_DIRECTORY,
        "--project-name",
        PROJECT_NAME,
        "-f",
        COMPOSE_FILES[0],
        "-f",
        COMPOSE_FILES[1],
    )
)
INSPECT_COMMAND = shlex.join(
    (
        "sh",
        "-c",
        f"{COMPOSE_PREFIX} config --quiet && {COMPOSE_PREFIX} ps --all --format json",
    )
)


async def inspect_stack():
    # Install Docker first, so the validation pipeline below runs against a
    # real daemon instead of exiting 127 (see provision_docker_compose_v2.py).
    # A kernel-blocked RedHat host is skipped, not failed: it gets its own
    # skip line and is left out of every read below.
    print("\n== Provisioning docker_compose_v2 (provision_docker_compose_v2.py) ==")
    blocked, _ = await provision_docker_compose_v2(INVENTORY)
    print_skips(blocked)
    entries = [entry for entry in INVENTORY if entry["host"] not in blocked]
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        # An action preserves a nonzero validation exit status; do not infer
        # validation success from a possibly empty parsed fact.
        results = await gather_action(hosts, Shell, command=INSPECT_COMMAND, sudo=True)
        for name, result in results.items():
            if result["exit_status"] != 0:
                # Surface the host's complaint (which compose file failed to
                # validate, or which project errored) instead of a bare status;
                # docker_compose_v2_up_check.py prints its CommandError likewise.
                raise RuntimeError(
                    f"{name}: Compose validation or inspection failed: "
                    f"{result['stderr'].strip()}"
                )
            # Preserve both JSON-array and newline-delimited Compose output.
            print(name, "containers:", result["stdout"].strip())
        versions = await gather_fact(hosts, docker_compose_v2.ComposeVersion, sudo=True)
        configs = await gather_fact(
            hosts,
            docker_compose_v2.ComposeRenderedConfig,
            PROJECT_DIRECTORY,
            COMPOSE_FILES,
            PROJECT_NAME,
            sudo=True,
        )
        for host in hosts:
            text = configs[host.name]
            if not text or not versions[host.name]:
                raise RuntimeError(
                    f"{host.name}: missing Compose version or configuration"
                )
            digest = hashlib.sha256(text.encode()).hexdigest()
            print(host.name, "Compose", versions[host.name], "config sha256", digest)
    finally:
        # gather_action closes its connections; subsequent fact reads reopen
        # them, so this caller owns their final cleanup.
        for host in hosts:
            await host.aclose()


async def main(argv=None):
    parse_args(__doc__, argv, read_only=True)
    await inspect_stack()


if __name__ == "__main__":
    asyncio.run(main())
