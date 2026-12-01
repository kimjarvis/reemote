# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: read snap and snapd system configuration over real SSH.

The inventory is loaded from ``inventory.json`` in the current working
directory. Ubuntu and RedHat hosts are guarded with ``is_ubuntu_or_redhat``;
the RedHat hosts are provisioned with the sibling ``provision_snap.py`` helper
before any fact is read. Alpine hosts are never contacted.

``SnapOptions`` runs ``snap get -d <name>`` and parses its JSON into a flat mapping.
Nested objects become dotted keys and scalar values become strings. The special
``system`` namespace reads snapd's global configuration, including proxy
settings. An empty configuration reads as ``{}``. A login-user read denied by
snapd is retried with the host-selected privilege method so the gathered state
remains accurate.

Run it with::

    uv run python examples/modules/snap/snap_snap_options.py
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
    SnapOptions,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_snap import provision_snap

PACKAGES = ("lxd", "system")


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Read only static inventory data when selecting eligible hosts."""
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        print("\n== Provisioning snap (provision_snap.py) ==")
        await provision_snap(inventory)

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_ubuntu_or_redhat): "
                + ", ".join(skipped)
                + " =="
            )

        for package in PACKAGES:
            values = await gather_fact(hosts, SnapOptions, package)
            for host in hosts:
                print(f"== {host.name}: snap.SnapOptions({package!r}) ==")
                print(json.dumps(values[host.name], indent=2))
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


if __name__ == "__main__":
    asyncio.run(main())
