# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: list compiled plugins with ``fluent_bit.FluentBitPlugins``.

``FluentBitPlugins`` parses the input, filter, output and processor sections of
``fluent-bit --help``. It returns sorted, qualified names such as
``input:tail`` and ``output:stdout`` so plugins with the same short name remain
distinguishable. An absent binary returns an empty list.

This example reads and validates ``inventory.json``, gathers the fact
concurrently and prints each host's list as JSON. Every connection is closed in
``finally``.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_plugins.py
"""

import asyncio
import json
from pathlib import Path

from reemote import (
    CommandError,
    FluentBitPlugins,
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
        plugins = await gather_fact(hosts, FluentBitPlugins)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"Fluent Bit plugin gather failed: {exc}")
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: FluentBitPlugins ==")
        print(json.dumps(plugins[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
