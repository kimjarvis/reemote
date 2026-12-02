# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather installed ``step-ca`` versions from a real inventory.

The inventory is read from ``inventory.json`` in the current working directory.
``StepCaVersion`` returns ``None`` when the binary is absent and otherwise parses
the Smallstep release version. Connections are closed in a ``finally`` block and
results are printed in inventory order.

Run it with::

    uv run python examples/modules/step_ca/step_ca_version.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, InventoryError, StepCaVersion, gather_fact, validate_inventory


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, StepCaVersion)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: step_ca.StepCaVersion ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
