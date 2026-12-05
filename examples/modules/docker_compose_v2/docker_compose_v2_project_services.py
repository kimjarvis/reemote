# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather service containers for one Compose project.

The inventory is read from ``inventory.json`` in the current working directory
and validated, then filtered to the ``Ubuntu`` (Docker) hosts this suite
supports; with no such host the example prints a notice and exits 0 rather than
failing. The compose files must already exist under ``/srv/app`` on the real SSH
hosts.
The fact returns raw ``docker compose ps --all --format json`` rows, including
service names, state and health. Pass ``sudo=True`` to ``gather_fact`` only when
the inventory user cannot access that Docker identity.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_project_services.py
"""

import asyncio
import json
from pathlib import Path

from reemote import (
    ComposeProjectServices,
    Host,
    InventoryError,
    gather_fact,
    validate_inventory,
)

SUPPORTED_FAMILIES = ("Ubuntu",)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        inventory = [e for e in inventory if e.get("family") in SUPPORTED_FAMILIES]
        if not inventory:
            print("== No Ubuntu host in the inventory; nothing to gather ==")
            return
        hosts = [Host.from_inventory(entry) for entry in inventory]
        services = await gather_fact(
            hosts, ComposeProjectServices, project_directory="/srv/app", project_name="app"
        )
        for host in hosts:
            print(host.name)
            print(json.dumps(services[host.name], indent=2))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    finally:
        for host in hosts:
            await host.aclose()


if __name__ == "__main__":
    asyncio.run(main())
