# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Print resolved Compose YAML for a project.

The inventory is read from ``inventory.json`` in the current working directory
and validated, then filtered to the ``Ubuntu`` (Docker) hosts this suite
supports; with no such host the example prints a notice and exits 0 rather than
failing. The real SSH hosts must already have ``/srv/app/compose.yaml``. The
fact returns YAML text after environment interpolation and overlay merging;
callers can hash it for drift detection or parse it with an optional YAML
library.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py
"""

import asyncio
import json
from pathlib import Path

from reemote import (
    ComposeRenderedConfig,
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
        configs = await gather_fact(
            hosts, ComposeRenderedConfig, project_directory="/srv/app", project_name="app"
        )
        for host in hosts:
            print(f"== {host.name} ==")
            print(configs[host.name])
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
