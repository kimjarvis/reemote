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
    ZfsFilesystems,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        filesystems = await gather_fact(hosts, ZfsFilesystems)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: zfs.ZfsFilesystems ==")
        print(json.dumps(filesystems[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
