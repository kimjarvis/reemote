# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd_networkd.NetworkdUnits`` fact on systemd hosts.

This is a *usage* example, not part of the library. It reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the target hosts from ``inventory.json`` in the current working directory
   and validate it up front with ``validate_inventory``, so a malformed file
   fails with an ``InventoryError`` before any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` and keep only the systemd hosts
   -- ``gather_fact`` has no ``when`` guard, so the OpenRC ``alpine`` host is
   filtered out of the host list before gathering.
3. Gather ``NetworkdUnits`` on every remaining host at once -- it fans the fact's
   ``process`` coroutine out with ``asyncio.gather`` and returns a host-name-keyed
   mapping -- then print each host's unit map with ``json.dumps``.

``NetworkdUnits`` inventories the admin-owned unit files systemd-networkd loads,
as filename -> ``NetworkdUnitInfo`` (``kind``, ``path``, ``mode``). One shell
walks the three glob groups in ``systemd.network``'s order (``.network`` matching
files, ``.netdev`` virtual-device definitions, ``.link`` device properties) and
prints a marker row per file with ``stat -c %a``'s octal mode, so an operation
can spot a stale or unexpected file without transferring any content. Vendor
(``/usr/lib/systemd/network``) and volatile (``/run/systemd/network``) units are
out of scope -- what netplan generates on Ubuntu lives under ``/run``, so a
stock host reads ``{}`` here even though its links are configured. For the
bytes of one file, see the companion ``systemd_networkd_networkd_unit_file.py``
example.

Every host's connection is closed with ``aclose`` once the facts are gathered.
The read needs no elevation: ``/etc/systemd/network`` is world-readable, and the
walk only runs ``test``, ``stat`` and ``printf``.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_networkd_units.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    NetworkdUnits,
    gather_fact,
    validate_inventory,
)


def is_systemd(host: Host) -> bool:
    """Host-list filter: the host runs systemd rather than OpenRC.

    Reads only static inventory data (``host.family``); the ``"Alpine"`` family
    uses OpenRC, where systemd-networkd is absent.
    """
    return host.family != "Alpine"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        systemd_hosts = [host for host in hosts if is_systemd(host)]
        skipped = [host.name for host in hosts if not is_systemd(host)]
        if skipped:
            print(f"== Skipping non-systemd hosts: {', '.join(skipped)} ==")

        units = await gather_fact(systemd_hosts, NetworkdUnits)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in systemd_hosts:
        print(f"== {host.name}: systemd_networkd.NetworkdUnits ==")
        print(json.dumps(units[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
