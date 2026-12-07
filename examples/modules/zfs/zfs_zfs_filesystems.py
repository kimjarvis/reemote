# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``zfs.ZfsFilesystems`` fact from a real inventory.

The inventory is read from ``inventory.json`` in the current working directory
and validated before any host is materialized. ``ZfsFilesystems`` gathers
``zfs get -H all`` once and projects the datasets whose ``type`` property is
``filesystem``. Values stay raw strings and the property source is ignored. No
family guard filters the inventory: ZFS is a userspace tool plus kernel module,
not a Linux distribution family, so target only hosts where you have installed
it. The projection shares ``ZfsDatasets``' command and simulated state.

**Host prerequisite.** This example needs OpenZFS installed and a pool to read,
and the script provisions both: before gathering it awaits ``provision_zfs`` from
the sibling ``provision_zfs.py``, which installs the tools (the ``zfs`` RPM from
the zfsonlinux ``zfs-kmod`` repository on RedHat, ``zfsutils-linux`` on Ubuntu),
loads the ``zfs`` module and creates a loopback-backed ``tank`` pool where none
exists. ``is_supported`` then filters the gather to the Ubuntu and RedHat
families the helper provisions -- the Alpine host, whose demo kernel ships no
ZFS module, is named on a ``== Skipped ... ==`` line and never connected. The
helper additionally probes each RedHat host for a module its running kernel can
load, and a host that fails is dropped by ``drop_blocked`` before the gather, on
its own ``== Skipped ... ==`` line -- the CentOS Stream 9 demo hosts do.

Every connection is closed with ``aclose`` in a ``finally`` block, and each
host's result is printed in inventory order as JSON.

Run it with::

    uv run python examples/modules/zfs/zfs_zfs_filesystems.py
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
from provision_zfs import drop_blocked, provision_zfs


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``), never a mutable fact, and
    stays a stable module-level function. ``gather_fact`` takes no ``when``
    parameter, so the predicate filters the host list before the fan-out -- the
    direct equivalent of a driver-side skip. These are the families
    ``provision_zfs`` installs OpenZFS on; the Alpine host outside them has no
    ZFS module, so it is never contacted.
    """
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install OpenZFS, load its module and bring up a ``tank`` pool before
        # the gather, so there is a real pool to read on a host that never had
        # ZFS (see provision_zfs.py).
        print("== Provisioning zfs (provision_zfs.py) ==")
        blocked = await provision_zfs(inventory)
        entries = drop_blocked(inventory, blocked)
        all_hosts = [Host.from_inventory(entry) for entry in entries]
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " =="
            )
        filesystems = await gather_fact(hosts, ZfsFilesystems)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: zfs.ZfsFilesystems ==")
        print(json.dumps(filesystems[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
