# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletGeneratorPath`` fact over SSH.

This is a *usage* example, not part of the library. It reads the located Quadlet
systemd generator binary on every host with ``gather_fact`` -- a plain ``Host``
over the real asyncssh transport, no two-phase deploy. The fact probes the
candidate generator paths and reports the first executable one, or ``None`` when
the host has no Quadlet support, so the fleet read tells you which machines can
run ``quadlet.validate``/``quadlet.unit`` before you target them.

The inventory is read from ``inventory.json`` in the current working directory;
every connection is closed with ``aclose`` once the facts are gathered.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_generator_path.py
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
    QuadletGeneratorPath,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        generators = await gather_fact(hosts, QuadletGeneratorPath)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        path = generators[host.name]
        print(f"== {host.name}: quadlet.QuadletGeneratorPath ==")
        print(path or "(no Quadlet generator installed)")


if __name__ == "__main__":
    asyncio.run(main())
