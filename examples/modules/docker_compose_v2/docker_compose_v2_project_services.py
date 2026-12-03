# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather service containers for one Compose project.

The compose files must already exist under ``/srv/app`` on the real SSH hosts.
The fact returns raw ``docker compose ps --all --format json`` rows, including
service names, state and health. Pass ``sudo=True`` to ``gather_fact`` only when
the inventory user cannot access that Docker identity.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_project_services.py
"""

import asyncio
import json

from reemote import ComposeProjectServices, Host, gather_fact

INVENTORY = [
    {"host": "web1", "family": "Ubuntu", "connection": {"address": "192.168.0.101", "username": "kjarvis", "known_hosts": None, "key_path": "~/.ssh/id_ed25519"}},
    {"host": "web2", "family": "Ubuntu", "connection": {"address": "192.168.0.102", "username": "kjarvis", "known_hosts": None, "key_path": "~/.ssh/id_ed25519"}},
]


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        services = await gather_fact(
            hosts, ComposeProjectServices, project_directory="/srv/app", project_name="app"
        )
        for host in hosts:
            print(host.name)
            print(json.dumps(services[host.name], indent=2))
    finally:
        for host in hosts:
            await host.aclose()


if __name__ == "__main__":
    asyncio.run(main())
