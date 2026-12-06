# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: read parsed Smallstep CA configuration from a real inventory.

The inventory is read from ``inventory.json``. ``StepCaConfig`` returns the
``ca.json`` object or ``None`` when absent; it retries protected reads with the
host's configured privilege method. Connections close in a ``finally`` block.
The demo hosts may ship no Smallstep binaries, so the harness first awaits
``provision_step_ca`` from the sibling ``provision_step_ca.py``, which installs
the pinned ``step`` and ``step-ca`` release assets before the gather. The
printed configuration is sensitive metadata: review it before sharing.

Run it with::

    uv run python examples/modules/step_ca/step_ca_config.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    InventoryError,
    StepCaConfig,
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
        results = await gather_fact(hosts, StepCaConfig, config_path="/etc/step-ca/config/ca.json")
    except (OSError, json.JSONDecodeError, InventoryError, CommandError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: step_ca.StepCaConfig ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
