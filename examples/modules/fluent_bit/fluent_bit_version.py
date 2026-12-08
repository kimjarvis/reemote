# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``fluent_bit.FluentBitVersion`` fact on real Ubuntu and RedHat hosts.

This read-only example reads and validates ``inventory.json``, materializes one
``Host`` per entry, guards the gather with ``is_fluent_bit_host`` (the
``"Ubuntu"`` and ``"RedHat"`` families -- the two this directory's examples
install on, since no ``apk`` index carries ``fluent-bit``), gathers
``FluentBitVersion`` concurrently on the hosts that pass and prints each host's
version as JSON. Skipped hosts are named on a ``== Skipped (when guard
is_fluent_bit_host): ... ==`` line and never connected. The fact tries
``fluent-bit`` on PATH and then the upstream tarball binary at
``/opt/fluent-bit/bin/fluent-bit``; an absent installation returns ``None``
rather than failing the gather.

Every connection opened by the gather is closed in ``finally``. The pytest
suite never runs this script against the network.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_version.py
"""

import asyncio
import json
from pathlib import Path

from reemote import (
    CommandError,
    FluentBitVersion,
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
    ``apk`` index carries the package), so an Alpine host could never report an
    installation of theirs; it is skipped on purpose and never connected.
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
        versions = await gather_fact(hosts, FluentBitVersion)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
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
