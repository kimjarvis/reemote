# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``podman.PodmanQuadlets`` fact from a real inventory.

The inventory is read from ``inventory.json`` in the current working directory
and validated before any host is materialized. ``PodmanQuadlets`` runs
``podman quadlet list --format=json`` and returns each quadlet's name, unit,
path, status and application.

No family guard filters the inventory: target only hosts where Podman is
installed and usable by the inventory user. Quadlet listing requires Podman
5.6.0 or newer. Every connection is closed with ``aclose`` in a ``finally``
block, and results are printed in inventory order.

Run it with::

    uv run python examples/modules/podman/podman_podman_quadlets.py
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
    PodmanQuadlets,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, PodmanQuadlets)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: podman.PodmanQuadlets ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
