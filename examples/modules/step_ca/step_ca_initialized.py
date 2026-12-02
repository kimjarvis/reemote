# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: check whether each target already has a ``ca.json`` file.

The inventory is read from ``inventory.json``. ``StepCaInitialized`` checks only
file existence, so it is safe to run before initialization and does not require
reading private CA configuration. Connections close in a ``finally`` block.

Run it with::

    uv run python examples/modules/step_ca/step_ca_initialized.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    StepCaInitialized,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, StepCaInitialized)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: step_ca.StepCaInitialized ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
