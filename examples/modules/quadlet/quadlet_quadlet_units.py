# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletUnits`` fact over SSH.

This is a *usage* example, not part of the library. It lists the Quadlet source
files in a generator directory on every host with ``gather_fact``, mapping each
file name to its ``QuadletUnit`` record (``{type, mtime}`` -- the suffix type and
the last-modified epoch). A missing directory reads as ``{}``. The default path is
the rootful ``/etc/containers/systemd``; pass a rootless path as the extra
argument to ``gather_fact`` (forwarded verbatim to the fact's ``process``).

The inventory is read from ``inventory.json`` in the current working directory;
connections are closed with ``aclose`` once gathered.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_units.py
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
    QuadletUnits,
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
        units = await gather_fact(hosts, QuadletUnits, "/etc/containers/systemd")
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
        print(f"== {host.name}: quadlet.QuadletUnits ==")
        print(json.dumps(units[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
