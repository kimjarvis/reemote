# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the pending whole-system apk upgrade plan on real Alpine servers.

The inventory is read from ``inventory.json`` in the current working directory,
validated, and materialized with ``Host.from_inventory``. Only hosts whose
static inventory family is ``Alpine`` are gathered; every other host is reported
as skipped without opening a connection.

``ApkUpgradable`` runs the read-only ``apk upgrade [flags] --simulate`` command
and returns one JSON-printable ``ApkPackageUpgrade`` dict per planned action.
An empty list means the simulation completed with no package changes. ``None``
means the output had no ``OK:`` footer, so no complete plan could be parsed.

Set ``AVAILABLE``, ``NO_CACHE`` and ``NO_SCRIPTS`` to inspect the same plan that
the corresponding ``apk.upgrade`` request would execute. The fact needs no
privilege escalation and never changes the host.

Run it with::

    uv run python examples/modules/apk/apk_apk_upgradable.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    ApkUpgradable,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

AVAILABLE = False
NO_CACHE = False
NO_SCRIPTS = False


def is_alpine(host: Host) -> bool:
    """Allow only hosts whose static inventory family is ``Alpine``."""
    return host.family == "Alpine"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_alpine(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")

        upgradable = await gather_fact(
            hosts, ApkUpgradable, AVAILABLE, NO_CACHE, NO_SCRIPTS
        )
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
        print(f"== {host.name}: apk.ApkUpgradable ==")
        print(json.dumps(upgradable[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
