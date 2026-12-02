# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``fluent_bit.FluentBitVersion`` fact on real hosts.

This read-only example validates an inline inventory, materializes one ``Host``
per entry, gathers ``FluentBitVersion`` concurrently and prints each host's
version as JSON. The fact tries ``fluent-bit`` on PATH and then the upstream
tarball binary at ``/opt/fluent-bit/bin/fluent-bit``; an absent installation
returns ``None`` rather than failing the gather.

Every connection opened by the gather is closed in ``finally``. The pytest
suite never runs this script against the network.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_version.py
"""

import asyncio
import json

from reemote import (
    CommandError,
    FluentBitVersion,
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
        versions = await gather_fact(hosts, FluentBitVersion)
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"Fluent Bit version gather failed: {exc}")
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: FluentBitVersion ==")
        print(json.dumps(versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
