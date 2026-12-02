# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: validate Fluent Bit configuration with ``FluentBitConfigCheck``.

The example gathers ``FluentBitConfigCheck`` for the default
``/etc/fluent-bit/fluent-bit.conf`` path on each real host. The fact runs
``fluent-bit --dry-run -c <path>`` and returns a JSON-serializable mapping with
``valid`` and ``errors`` fields, so a missing binary or invalid configuration is
reported as data rather than aborting the whole gather.

Hosts are materialized from the inline inventory, gathered concurrently and
closed in ``finally``. Edit ``INVENTORY`` to target your own machines.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_config_check.py
"""

import asyncio
import json

from reemote import (
    CommandError,
    FluentBitConfigCheck,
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
        checks = await gather_fact(hosts, FluentBitConfigCheck)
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
