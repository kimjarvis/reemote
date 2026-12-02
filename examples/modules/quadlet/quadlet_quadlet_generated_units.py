# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletGeneratedUnits`` fact over SSH.

This is a *usage* example, not part of the library. It runs one
``systemctl show`` over the generated systemd unit names you pass and maps each to
its ``QuadletGeneratedUnit`` record (``{load, active, enabled}``) -- the state
``quadlet.service`` reconciles against. The unit names are the *generated* ones
(``web.container`` generates ``web.service``, ``db.pod`` generates
``db-pod.service``), supplied as a tuple via the fact's ``process`` argument.

The inventory is read from ``inventory.json`` in the current working directory;
connections are closed with ``aclose`` once gathered.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_generated_units.py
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
    QuadletGeneratedUnits,
    gather_fact,
    validate_inventory,
)

# The generated systemd unit names to inspect (not the ``.container`` sources).
UNITS = ("web.service", "db-pod.service")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        generated = await gather_fact(hosts, QuadletGeneratedUnits, UNITS)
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
        print(f"== {host.name}: quadlet.QuadletGeneratedUnits ==")
        print(json.dumps(generated[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
