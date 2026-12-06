# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: check whether each target already has a ``ca.json`` file.

The inventory is read from ``inventory.json``. ``StepCaInitialized`` checks only
file existence, so it is safe to run before initialization and does not require
reading private CA configuration. Connections close in a ``finally`` block. The
demo hosts may ship no Smallstep binaries, so the harness first awaits
``provision_step_ca`` from the sibling ``provision_step_ca.py``, which installs
the pinned ``step`` and ``step-ca`` release assets before the gather; the probe
answer is then about an absent CA, not an absent CLI.

Run it with::

    uv run python examples/modules/step_ca/step_ca_initialized.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    InventoryError,
    StepCaInitialized,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_step_ca import provision_step_ca


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("\n== Provisioning step_ca (provision_step_ca.py) ==")
        await provision_step_ca(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, StepCaInitialized)
    except (OSError, json.JSONDecodeError, InventoryError, CommandError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: step_ca.StepCaInitialized ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
