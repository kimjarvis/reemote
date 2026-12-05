# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``podman.PodmanSystemInfo`` fact from a real inventory.

The Docker Buildx CLI this suite used to drive is absent on Enterprise Linux (the
AlmaLinux 10 demo host has no ``docker``/``buildx`` package), so the examples now
use Podman, the EL-native container runtime, instead. ``provision_podman`` installs
Podman first, then this script reads each host's report.

The inventory is read from ``inventory.json`` in the current working directory and
validated before any host is materialized, then filtered to the ``Ubuntu`` and
``RedHat`` families this suite supports; with no host of either family the example
prints a notice and exits 0 rather than failing. ``PodmanSystemInfo`` runs
``podman system info --format=json`` and returns the complete JSON object,
including host, storage and version information -- the Podman analogue of the old
``buildx`` availability probe. Every connection is closed with ``aclose`` in
``finally``, and results print in inventory order.

Run it with::

    uv run python examples/modules/buildx/buildx_available.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PodmanSystemInfo,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The podman provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_podman`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_podman import provision_podman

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
        await provision_podman(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, PodmanSystemInfo)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: podman.PodmanSystemInfo ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
