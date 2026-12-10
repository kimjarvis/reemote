# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``netplan.NetplanFiles`` fact on real Ubuntu and RedHat hosts.

The script reads and validates ``inventory.json``, materializes its entries
with ``Host.from_inventory``, filters to the ``"Ubuntu"`` and ``"RedHat"``
families, awaits ``provision_netplan`` so the generator and its ``/etc/netplan``
directory are present on the RedHat hosts, and gathers the configuration file
listing concurrently with ``gather_fact``. A second gather
points the same fact at ``/run/netplan``, the directory the generator renders
into, to show the ``path`` argument.

The fact runs a plain unprivileged ``find``: ``/etc/netplan`` itself is
world-readable even though the files inside it are ``0600``, so no elevation is
needed to see *which* files exist -- only to read them (that is
``NetplanFile``'s job). A missing directory is swallowed, so the answer is an
empty list rather than an error. Files are sorted, and because netplan merges
its drop-ins in lexicographic order the list is also the **merge order** --
which is why a managed drop-in is conventionally numbered higher than the
vendor's (``50-cloud-init.yaml`` here, ``60-eth0.yaml`` there). Note that
``.yml`` files are listed as *on disk* even though the generator only reads
``*.yaml``, so they are visible here and refused by ``netplan.config``.

Edit ``inventory.json`` to target your own machines before running this example.
Every opened connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/netplan/netplan_netplan_files.py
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

        # Ensure the generator is installed so /etc/netplan exists on RedHat.
        await provision_netplan(inventory)

        # The default directory the netplan generator reads.
        configured = await gather_fact(hosts, NetplanFiles)
        # The same fact on another directory: what the generator rendered.
        rendered = await gather_fact(hosts, NetplanFiles, "/run/netplan")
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
        print(f"== {host.name}: netplan.NetplanFiles ==")
        print(json.dumps(configured[host.name], indent=2))
        print(f"== {host.name}: netplan.NetplanFiles('/run/netplan') ==")
        print(json.dumps(rendered[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
