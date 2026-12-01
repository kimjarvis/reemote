# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``dnf.DnfUpgradable`` fact on real RedHat servers.

The inventory is read from ``inventory.json`` in the current working directory.
Hosts outside the ``"RedHat"`` family are skipped before any connection opens.
``gather_fact`` runs the fact concurrently and returns host-name-keyed lists of
``{name, installed, candidate}`` rows, printed as JSON.

``DnfUpgradable`` treats ``dnf check-update``'s exit status 100 as success,
parses the available upgrades, and joins them with installed rpm versions. A
fully up-to-date host returns an empty list. This is the change-management view
to inspect before applying ``dnf.packages(latest=True)``, which uses the same
fact internally and becomes a no-op once those upgrades are applied.

Run it with::

    uv run python examples/modules/dnf/dnf_dnf_upgradable.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    DnfUpgradable,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)


def is_redhat(host: Host) -> bool:
    """Select only hosts whose inventory family is ``"RedHat"``."""
    return host.family == "RedHat"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if not is_redhat(host)]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")

        upgradable = await gather_fact(hosts, DnfUpgradable)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: dnf.DnfUpgradable ==")
        print(json.dumps(upgradable[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
