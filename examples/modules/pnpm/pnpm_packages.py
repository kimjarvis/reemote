# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``pnpm.PnpmPackages`` on the Ubuntu and RedHat demo hosts.

The inventory comes from ``inventory.json`` in the current working directory.
This read-only example provisions pnpm first, gathers the globally installed
packages with ``gather_fact``, and prints each eligible host's entries as JSON.
An entry carries the package ``name`` and the ``version`` pnpm reports; linked
local packages keep values such as ``link:../local``.

Pass ``directory=...`` to ``PnpmPackages.process`` to inspect one project tree
instead of the global one. Only dependencies, devDependencies and
optionalDependencies declared by the manifest are reported; pnpm's
unsavedDependencies group is deliberately excluded.

Ubuntu 22.04 never reaches the gather: its archive Node cannot install pnpm, so
the shared provisioner gates that release out and the example drops the host with
a ``== Skipped`` line first.

Run it with::

    uv run python examples/modules/pnpm/pnpm_packages.py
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
    PnpmPackages,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pnpm import drop_blocked, provision_pnpm


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Keep the gather on the families where the example provisions pnpm."""
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        blocked = await provision_pnpm(inventory)
        inventory = drop_blocked(inventory, blocked)
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("== Skipped: " + ", ".join(skipped) + " ==")
        packages = await gather_fact(hosts, PnpmPackages)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: pnpm.PnpmPackages ==")
        print(json.dumps(packages[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
