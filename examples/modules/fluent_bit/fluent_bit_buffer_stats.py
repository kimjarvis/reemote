# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: read Fluent Bit buffer stats with ``FluentBitBufferStats`` on real hosts.

Targets are the ``"Ubuntu"`` and ``"RedHat"`` family hosts the directory's
examples install on -- see the ``is_fluent_bit_host`` guard below.

The fact requests ``http://127.0.0.1:2020/api/v1/storage`` on each target and
returns the decoded JSON object. Fluent Bit must enable its HTTP server and
``storage.metrics``; an unavailable endpoint, missing ``curl`` or malformed JSON
returns ``{}``.

This read-only example reads and validates ``inventory.json``, guards the gather
with ``is_fluent_bit_host`` (the ``"Ubuntu"`` and ``"RedHat"`` families -- the
two this directory's examples install on, since no ``apk`` index carries
``fluent-bit``), gathers concurrently on the hosts that pass and prints each
host's statistics as JSON. Skipped hosts are named on a ``== Skipped (when
guard is_fluent_bit_host): ... ==`` line and never connected. Every connection
is closed in ``finally``.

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


def is_fluent_bit_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``), never a mutable fact --
    the rule every ``when`` predicate follows so the guard stays stable. The
    directory's examples install ``fluent-bit`` on those two families only (no
    ``apk`` index carries the package), so an Alpine host could never serve the
    metrics endpoint of theirs; it is skipped on purpose and never connected.
    """
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # gather_fact takes no ``when`` of its own, so filtering the host list
        # is the equivalent of the driver skipping a guarded request -- the
        # skipped hosts never reach the fan-out and are never connected.
        hosts = [host for host in all_hosts if is_fluent_bit_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("== Skipped (when guard is_fluent_bit_host): " + ", ".join(skipped) + " ==")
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
