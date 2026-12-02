# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather logrotate's last-rotation state from a real inventory.

The inventory is read from ``inventory.json`` in the current working directory.
``LogrotateStatus`` parses ``/var/lib/logrotate/status`` into log paths and
normalized timestamps, skipping the version header and malformed rows.
Connections are closed in a ``finally`` block.

Run it with::

    uv run python examples/modules/logrotate/logrotate_status.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    LogrotateStatus,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, LogrotateStatus)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: logrotate.LogrotateStatus ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
