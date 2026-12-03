# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Validate staged configuration and inspect container IDs without changing the stack."""

import asyncio
import hashlib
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
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        # An action preserves a nonzero validation exit status; do not infer
        # validation success from a possibly empty parsed fact.
        results = await gather_action(hosts, Shell, command=INSPECT_COMMAND, sudo=True)
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise RuntimeError(f"{name}: Compose validation or inspection failed")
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
