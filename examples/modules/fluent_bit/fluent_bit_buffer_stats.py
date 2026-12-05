# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: read Fluent Bit buffer statistics with ``FluentBitBufferStats``.

The fact requests ``http://127.0.0.1:2020/api/v1/storage`` on each target and
returns the decoded JSON object. Fluent Bit must enable its HTTP server and
``storage.metrics``; an unavailable endpoint, missing ``curl`` or malformed JSON
returns ``{}``.

This read-only example reads and validates ``inventory.json``, gathers
concurrently and prints each host's statistics as JSON. Every connection is
closed in ``finally``.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_buffer_stats.py
"""

import asyncio
import json
from pathlib import Path

from reemote import (
    CommandError,
    FluentBitBufferStats,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        stats = await gather_fact(hosts, FluentBitBufferStats)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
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
