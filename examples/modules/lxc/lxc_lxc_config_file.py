# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``lxc.LxcConfigFile`` fact from a real inventory.

The inventory is read from ``inventory.json`` in the current working directory
and validated before any host is materialized. The example first gathers
``LxcConfigPath`` so it reads each host's configured container directory, then
prints the raw config text for a container named ``web1``. The raw-content fact
distinguishes an absent file (``null``) from an empty file (``\"\"``) and preserves
comments and newlines for spool-and-install edits.

No family guard filters the inventory: target only hosts where classic LXC is
installed and the inventory user can elevate. Every connection is closed with
``aclose`` in a ``finally`` block.

Run it with::

    uv run python examples/modules/lxc/lxc_lxc_config_file.py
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
    LxcConfigFile,
    LxcConfigPath,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        paths = await gather_fact(hosts, LxcConfigPath, sudo=True)
        # gather_fact's positional arguments are shared across hosts, while
        # lxc.lxcpath is host-specific, so read each raw file with its own path.
        results = {
            host.name: await LxcConfigFile.process(
                host, "web1", paths[host.name], sudo=True
            )
            for host in hosts
        }
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: lxc.LxcConfigFile(web1) ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
