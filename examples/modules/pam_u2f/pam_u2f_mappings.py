# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather ``pam_u2f.PamU2fMappings`` without changing the host.

The script reads and validates ``inventory.json`` and groups centralized
credential lines from ``/etc/u2f_mappings`` by username. Credentials contain
public authentication material, never private keys. An absent or unreadable file
produces an empty object. Edit the inventory before running; connections close
in ``finally``.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_mappings.py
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
    PamU2fMappings,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        mappings = await gather_fact(hosts, PamU2fMappings, sudo=True)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: PamU2fMappings ==")
        print(json.dumps(mappings[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
