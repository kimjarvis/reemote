# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``zfs.ZfsFilesystems`` fact from a real inventory.

This is a *usage* example, not part of the library. Read the target hosts from
the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
validate it up front with ``validate_inventory`` before any host is
materialized. ``ZfsFilesystems`` gathers ``zfs get -H all`` once and projects
the datasets whose ``type`` property is ``filesystem``. Values stay raw strings
and the property source is ignored. The projection shares ``ZfsDatasets``'
command and simulated state.

**Host prerequisite.** OpenZFS and a ``tank`` pool are assumed already
provisioned: run the standalone ``provision_zfs.py --inventory inventory.json
--present True`` first (it installs the tools -- the ``zfs`` RPM from the
zfsonlinux ``zfs-kmod`` repository on RedHat, ``zfsutils-linux`` on Ubuntu --
loads the ``zfs`` module and creates the loopback-backed pool). This example
does not provision it. ``is_supported`` filters the gather to the Ubuntu and
RedHat families ``SUPPORTED_FAMILIES`` lists -- the Alpine host, whose demo
kernel ships no ZFS module, is named on a ``== Skipped ... ==`` line and never
connected. Because the prebuilt ``kmod-zfs`` carries no ``kernel-core`` pin,
the read-only capability probe ``blocked_hosts`` asks each RedHat host whether
its running kernel can load the module, and a host that fails is dropped by
``drop_blocked`` before the gather, on its own ``== Skipped ... ==`` line --
the CentOS Stream 9 demo hosts do.

Every connection is closed with ``aclose`` in a ``finally`` block, and each
host's result is printed in inventory order as JSON.

Run it with::

    uv run python examples/modules/zfs/zfs_zfs_filesystems.py --inventory inventory.json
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
    PrivilegeError,
    ZfsFilesystems,
    gather_fact,
    validate_inventory,
)

# The ZFS provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_zfs`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_zfs import (
    SUPPORTED_FAMILIES,
    blocked_hosts,
    drop_blocked,
    inventory_parser,
)


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact, and
    stays a stable module-level function. ``gather_fact`` takes no ``when``
    parameter, so the predicate filters the host list before the fan-out -- the
    direct equivalent of a driver-side skip. These are the families
    ``provision_zfs.py`` provisions OpenZFS on; the Alpine host outside them has
    no ZFS module, so it is never contacted.
    """
    return host.family in SUPPORTED_FAMILIES


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        blocked = await blocked_hosts(inventory)
        entries = drop_blocked(inventory, blocked)
        all_hosts = [Host.from_inventory(entry) for entry in entries]
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " =="
            )
        filesystems = await gather_fact(hosts, ZfsFilesystems)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: zfs.ZfsFilesystems ==")
        print(json.dumps(filesystems[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
