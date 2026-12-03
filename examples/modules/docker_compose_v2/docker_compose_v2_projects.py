# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather known Docker Compose projects from real hosts.

The inventory targets two SSH machines running Docker Compose. ``gather_fact``
reads ``docker compose ls --all --format json`` and prints the raw project rows,
including stopped projects. This example is read-only and closes its hosts.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_projects.py
"""

import asyncio
import json

from reemote import ComposeProjects, Host, gather_fact

INVENTORY = [
    {"host": "web1", "family": "Ubuntu", "connection": {"address": "192.168.0.101", "username": "kjarvis", "known_hosts": None, "key_path": "~/.ssh/id_ed25519"}},
    {"host": "web2", "family": "Ubuntu", "connection": {"address": "192.168.0.102", "username": "kjarvis", "known_hosts": None, "key_path": "~/.ssh/id_ed25519"}},
]


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        projects = await gather_fact(hosts, ComposeProjects)
        for host in hosts:
            print(host.name)
            print(json.dumps(projects[host.name], indent=2))
    finally:
        for host in hosts:
            await host.aclose()


if __name__ == "__main__":
    asyncio.run(main())
