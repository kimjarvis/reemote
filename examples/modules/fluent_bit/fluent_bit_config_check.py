# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: validate Fluent Bit configuration with ``FluentBitConfigCheck`` on real Ubuntu and RedHat hosts.

The example gathers ``FluentBitConfigCheck`` for the default
``/etc/fluent-bit/fluent-bit.conf`` path on each real host. The fact runs
``fluent-bit --dry-run -c <path>`` and returns a JSON-serializable mapping with
``valid`` and ``errors`` fields, so a missing binary or invalid configuration is
reported as data rather than aborting the whole gather.

Hosts are read from ``inventory.json`` in the current working directory and
validated, then the gather is guarded with ``is_fluent_bit_host`` (the
``"Ubuntu"`` and ``"RedHat"`` families -- the two this directory's examples
install on, since no ``apk`` index carries ``fluent-bit``). Skipped hosts are
named on a ``== Skipped (when guard is_fluent_bit_host): ... ==`` line and never
connected; the guarded hosts are gathered concurrently and closed in ``finally``.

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


def is_fluent_bit_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``), never a mutable fact --
    the rule every ``when`` predicate follows so the guard stays stable. The
    directory's examples install ``fluent-bit`` on those two families only (no
    ``apk`` index carries the package), so an Alpine host could never report a
    configuration of theirs to validate; it is skipped on purpose and never
    connected.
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
