# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: read one netplan file's raw text with ``netplan.NetplanFile``.

The script reads and validates ``inventory.json``, materializes its entries
with ``Host.from_inventory`` and filters to the ``"Ubuntu"`` and ``"RedHat"``
families, awaiting ``provision_netplan`` so a ``/etc/netplan`` directory exists on
the RedHat hosts. It first
gathers ``NetplanFiles`` to learn which drop-ins each host has, then reads the
**last** file per host -- the highest-numbered one, i.e. the drop-in that wins
where two files set the same key -- with ``NetplanFile.process``. The path
differs per host, so the reads are awaited together with ``asyncio.gather``
rather than through ``gather_fact``, which takes one shared fact argument.

The fact answers the raw YAML text of one file (``str``), or ``None`` when the
file does not exist. A marker distinguishes the three states the shell can
report -- missing, present-but-unreadable, present-and-read -- and an empty file
reads as ``""`` rather than ``None``. Because netplan files are ``0600`` and
root-owned, a login user normally gets the unreadable marker; the fact then
re-reads the same compound through the escalation tool the inventory selects, so
this gather works over an unprivileged SSH login. A host that cannot elevate at
all reports the file as absent: content the reading identity cannot see is
exactly what ``netplan.config`` cannot compare against, so it would write.

Edit ``inventory.json`` to target your own machines before running this example.
Every opened connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/netplan/netplan_netplan_file.py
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
    NetplanFile,
    NetplanFiles,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The netplan provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_netplan`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_netplan import provision_netplan


def is_netplan_host(host: Host) -> bool:
    """``when`` guard: the host runs netplan (the ``Ubuntu`` or ``RedHat`` family)."""
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_netplan_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_netplan_host): " + ", ".join(skipped) + " =="
            )

        # Ensure the generator (and /etc/netplan) is present on RedHat.
        await provision_netplan(inventory)

        paths = await gather_fact(hosts, NetplanFiles)
        targets = [(host, paths[host.name][-1]) for host in hosts if paths[host.name]]
        contents = await asyncio.gather(
            *(NetplanFile.process(host, path) for host, path in targets)
        )
        read_back = {
            host.name: (path, content)
            for (host, path), content in zip(targets, contents)
        }
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        if host.name not in read_back:
            print(f"== {host.name}: netplan.NetplanFile ==")
            print("(no netplan files to read)")
            continue
        path, content = read_back[host.name]
        print(f"== {host.name}: netplan.NetplanFile('{path}') ==")
        print(content if content is not None else "(unreadable)")


if __name__ == "__main__":
    asyncio.run(main())
