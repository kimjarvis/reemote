# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the four ``systemd_journald`` facts on real systemd hosts.

The script materializes the inline inventory with ``Host.from_inventory``, gathers
``JournaldConfig``, ``JournaldDiskUsage``, ``JournaldStorageMode`` and
``JournaldVerifyStatus`` concurrently for each host, and prints the results as JSON.
The facts are read-only and need no elevation.

Replace the example addresses, username and key path with your own inventory before
running. The offline pytest suite imports this script but never opens its SSH
connections.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_facts.py
"""

import asyncio
import json
import sys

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

INVENTORY = [
    {
        "host": "web1",
        "family": "RedHat",
        "connection": {
            "address": "192.168.0.101",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
    {
        "host": "web2",
        "family": "RedHat",
        "connection": {
            "address": "192.168.0.224",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]

FACTS = (
    JournaldConfig,
    JournaldDiskUsage,
    JournaldStorageMode,
    JournaldVerifyStatus,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        validate_inventory(INVENTORY)
        hosts = [Host.from_inventory(entry) for entry in INVENTORY]
        results = {fact.__name__: await gather_fact(hosts, fact) for fact in FACTS}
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
