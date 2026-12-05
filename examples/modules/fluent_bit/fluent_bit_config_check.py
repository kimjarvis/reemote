# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: validate Fluent Bit configuration with ``FluentBitConfigCheck``.

The example gathers ``FluentBitConfigCheck`` for the default
``/etc/fluent-bit/fluent-bit.conf`` path on each real host. The fact runs
``fluent-bit --dry-run -c <path>`` and returns a JSON-serializable mapping with
``valid`` and ``errors`` fields, so a missing binary or invalid configuration is
reported as data rather than aborting the whole gather.

Hosts are read from ``inventory.json`` in the current working directory,
validated, gathered concurrently and closed in ``finally``.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_config_check.py
"""

import asyncio
import json
from pathlib import Path

from reemote import (
    CommandError,
    FluentBitConfigCheck,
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
        checks = await gather_fact(hosts, FluentBitConfigCheck)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"Fluent Bit configuration check failed: {exc}")
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: FluentBitConfigCheck ==")
        print(json.dumps(checks[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
