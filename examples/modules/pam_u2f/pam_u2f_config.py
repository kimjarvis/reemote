# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather ``pam_u2f.PamU2fConfig`` without changing the host.

The script reads and validates ``inventory.json`` and gathers active
``name = value`` settings from ``/etc/security/pam_u2f.conf`` concurrently.
An absent or unreadable file produces an empty object. Edit the inventory before
running; every connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_config.py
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
    PamU2fConfig,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        config = await gather_fact(hosts, PamU2fConfig, sudo=True)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: PamU2fConfig ==")
        print(json.dumps(config[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
