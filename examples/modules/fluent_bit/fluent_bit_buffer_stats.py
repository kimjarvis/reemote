# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: read Fluent Bit buffer statistics with ``FluentBitBufferStats``.

The fact requests ``http://127.0.0.1:2020/api/v1/storage`` on each target and
returns the decoded JSON object. Fluent Bit must enable its HTTP server and
``storage.metrics``; an unavailable endpoint, missing ``curl`` or malformed JSON
returns ``{}``.

This read-only example validates its inline inventory, gathers concurrently and
prints each host's statistics as JSON. Every connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_buffer_stats.py
"""

import asyncio
import json

from reemote import (
    CommandError,
    FluentBitBufferStats,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

INVENTORY = [
    {
        "host": "web1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.101",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
    {
        "host": "web2",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.102",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]


async def main() -> None:
    hosts: list[Host] = []
    try:
        validate_inventory(INVENTORY)
        hosts = [Host.from_inventory(entry) for entry in INVENTORY]
        stats = await gather_fact(hosts, FluentBitBufferStats)
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"Fluent Bit buffer-stat gather failed: {exc}")
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: FluentBitBufferStats ==")
        print(json.dumps(stats[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
