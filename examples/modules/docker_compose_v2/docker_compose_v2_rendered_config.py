# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Print resolved Compose YAML for a project.

The inventory is read from ``inventory.json`` in the current working directory
and validated, then filtered to the ``Ubuntu`` and ``RedHat`` (Docker) hosts
this suite supports; with no such host the example prints a notice and exits 0
rather than failing. Provisioning seeds ``/srv/app/compose.yaml`` on the real SSH hosts. The
fact returns YAML text after environment interpolation and overlay merging;
callers can hash it for drift detection or parse it with an optional YAML
library.

The demo hosts may ship no Docker at all, so the script first awaits
``provision_docker_compose_v2`` from the sibling
``provision_docker_compose_v2.py`` -- which installs the family's Docker
engine and Compose plugin (the Ubuntu archive pair, or the vendor CE set over
its own dnf channel on RedHat) and seeds the demo ``/srv/app`` project --
before running its own example. A host whose kernel fails the provisioner's
capability probe is named with a skip line and then left alone.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    ComposeRenderedConfig,
    Host,
    InventoryError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits in this directory; make sure it is on
# sys.path so ``import provision_docker_compose_v2`` resolves whether the
# example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_docker_compose_v2 import drop_blocked, provision_docker_compose_v2

SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        inventory = [e for e in inventory if e.get("family") in SUPPORTED_FAMILIES]
        if not inventory:
            print("== No Ubuntu/RedHat host in the inventory; nothing to gather ==")
            return
        # Install Docker and seed the demo project on every supported host
        # first, so the example runs against a real daemon instead of
        # exiting 127 (see provision_docker_compose_v2.py).
        print("\n== Provisioning docker_compose_v2 (provision_docker_compose_v2.py) ==")
        blocked = await provision_docker_compose_v2(inventory)
        inventory = drop_blocked(inventory, blocked)
        if not inventory:
            print("== No host left after the capability skips; nothing to gather ==")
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
