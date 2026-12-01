# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``npm.NpmOutdated`` on the Ubuntu and RedHat demo hosts.

The inventory comes from ``inventory.json`` in the current working directory.
This read-only example provisions npm first, then prints each eligible host's
pending updates as JSON. Every entry reports the installed ``current`` version,
the newest version allowed by the manifest's range (``wanted``), and the newest
published version (``latest``). A package is absent only when ``current``,
``wanted`` and ``latest`` all match. An entry can therefore have ``wanted`` equal
to ``current`` when ``latest`` lies outside the manifest's range;
``npm.packages(latest=True)`` does not update that package.

Pass ``directory=...`` to inspect one project tree instead of the global prefix,
``prefix=...`` to inspect a relocated global prefix, and ``executable`` or
``registry`` to select the npm binary and registry. These are the same
arguments ``npm.packages(latest=True)`` uses when deciding what to update.

Run it with::

    uv run python examples/modules/npm/npm_outdated.py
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
    NpmOutdated,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_npm import provision_npm


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Keep the gather on the families where the example provisions npm."""
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        await provision_npm(inventory)
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("== Skipped: " + ", ".join(skipped) + " ==")
        outdated = await gather_fact(hosts, NpmOutdated)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: npm.NpmOutdated ==")
        print(json.dumps(outdated[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
