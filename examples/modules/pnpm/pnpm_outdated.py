# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``pnpm.PnpmOutdated`` for one project on the demo hosts.

The example reads ``inventory.json``, provisions Node.js/npm/pnpm on Ubuntu and
RedHat, and prints each eligible host's pending package updates as JSON. The
shared provisioner stages ``PROJECT_DIRECTORY`` with a manifest pinning an
outdated dependency, which is the pending change this fact reports; pnpm answers
from the manifest, so neither a ``pnpm-lock.yaml`` nor ``node_modules`` has to
exist yet.

Every entry reports the installed ``current`` version, the newest version allowed
by the manifest's range (``wanted``), the newest published version (``latest``),
the manifest ``dependency_type``, and whether pnpm marks the package
``is_deprecated``. pnpm exits 1 when updates exist; the fact treats that as a
successful answer. A deprecation-only entry can have ``current == latest`` and is
still reported so callers can inspect it without running an update.

The read uses ``sudo=True`` for a root-owned project. Remove that argument for a
user-owned project. Alpine is skipped because the shared npm provisioner has no
Alpine implementation; the provisioner additionally gates out Ubuntu 22.04,
whose archive Node cannot run pnpm's installer, and the example drops that host
with a ``== Skipped`` line before gathering.

Run it with::

    uv run python examples/modules/pnpm/pnpm_outdated.py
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
    PnpmOutdated,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pnpm import PROJECT_DIRECTORY, drop_blocked, provision_pnpm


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
        outdated = await gather_fact(
            hosts, PnpmOutdated, directory=PROJECT_DIRECTORY, sudo=True
        )
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: pnpm.PnpmOutdated ==")
        print(json.dumps(outdated[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
