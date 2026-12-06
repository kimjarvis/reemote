# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather parsed logrotate rules from a real inventory.

The inventory is read from ``inventory.json`` in the current working directory.
``LogrotateConfig`` reads ``/etc/logrotate.conf`` and every regular file in
``/etc/logrotate.d`` in one round trip, returning structured rules with scripts
and unrecognized directives preserved. Connections are closed in ``finally``.
The demo hosts may ship no logrotate, so the harness first awaits
``provision_logrotate`` from the sibling ``provision_logrotate.py``, which
installs the family's own package -- and with it the ``/etc/logrotate.conf``
this fact parses -- before the gather.

Run it with::

    uv run python examples/modules/logrotate/logrotate_config.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    InventoryError,
    LogrotateConfig,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_logrotate import provision_logrotate


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("\n== Provisioning logrotate (provision_logrotate.py) ==")
        await provision_logrotate(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, LogrotateConfig)
    except (OSError, json.JSONDecodeError, InventoryError, CommandError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: logrotate.LogrotateConfig ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
