# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Print the installed Docker Compose version on real SSH hosts.

This read-only gather runs ``docker compose version``. Pass
``compose_command="docker-compose"`` to inspect the legacy v1 CLI instead.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_version.py
"""

import asyncio

from reemote import ComposeVersion, Host, gather_fact

INVENTORY = [
    {"host": "web1", "family": "Ubuntu", "connection": {"address": "192.168.0.101", "username": "kjarvis", "known_hosts": None, "key_path": "~/.ssh/id_ed25519"}},
    {"host": "web2", "family": "Ubuntu", "connection": {"address": "192.168.0.102", "username": "kjarvis", "known_hosts": None, "key_path": "~/.ssh/id_ed25519"}},
]


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        versions = await gather_fact(hosts, ComposeVersion)
        for host in hosts:
            print(f"{host.name}: {versions[host.name]}")
    finally:
        for host in hosts:
            await host.aclose()


if __name__ == "__main__":
    asyncio.run(main())
