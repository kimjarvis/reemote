# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Print resolved Compose YAML for a project.

The real SSH hosts must already have ``/srv/app/compose.yaml``. The fact returns
YAML text after environment interpolation and overlay merging; callers can hash
it for drift detection or parse it with an optional YAML library.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py
"""

import asyncio

from reemote import ComposeRenderedConfig, Host, gather_fact

INVENTORY = [
    {"host": "web1", "family": "Ubuntu", "connection": {"address": "192.168.0.101", "username": "kjarvis", "known_hosts": None, "key_path": "~/.ssh/id_ed25519"}},
    {"host": "web2", "family": "Ubuntu", "connection": {"address": "192.168.0.102", "username": "kjarvis", "known_hosts": None, "key_path": "~/.ssh/id_ed25519"}},
]


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        configs = await gather_fact(
            hosts, ComposeRenderedConfig, project_directory="/srv/app", project_name="app"
        )
        for host in hosts:
            print(f"== {host.name} ==")
            print(configs[host.name])
    finally:
        for host in hosts:
            await host.aclose()


if __name__ == "__main__":
    asyncio.run(main())
