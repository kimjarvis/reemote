# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the four ``systemd_journald`` facts on real systemd hosts.

The script reads ``inventory.json`` in the current working directory and builds
one ``Host`` per entry, gathers
``JournaldConfig``, ``JournaldDiskUsage``, ``JournaldStorageMode`` and
``JournaldVerifyStatus`` concurrently for each host, and prints the results as JSON.
The facts are read-only and need no elevation.

Every host in the inventory is targeted, so point ``inventory.json`` at your own
systemd hosts before running. The offline pytest suite imports this script but
never opens its SSH connections.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_facts.py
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
    JournaldConfig,
    JournaldDiskUsage,
    JournaldStorageMode,
    JournaldVerifyStatus,
    gather_fact,
    validate_inventory,
)

FACTS = (
    JournaldConfig,
    JournaldDiskUsage,
    JournaldStorageMode,
    JournaldVerifyStatus,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = {fact.__name__: await gather_fact(hosts, fact) for fact in FACTS}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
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
        print(f"== {host.name} ==")
        payload = {name: values[host.name] for name, values in results.items()}
        print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
