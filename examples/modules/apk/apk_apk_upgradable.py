# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the pending whole-system apk upgrade plan on real Alpine servers.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``), validated, and materialized with ``Host.from_inventory``.
Only hosts whose static inventory family is ``Alpine`` are gathered; every other
host is reported as skipped without opening a connection.

``ApkUpgradable`` runs the read-only ``apk upgrade [flags] --simulate`` command
and returns one JSON-printable ``ApkPackageUpgrade`` dict per planned action.
An empty list means the simulation completed with no package changes. ``None``
means the output had no ``OK:`` footer, so no complete plan could be parsed.

The script gathers twice: first with the default ``AVAILABLE``, ``NO_CACHE`` and
``NO_SCRIPTS`` flags, then with all three set, inspecting the same flagged
simulation the matching ``apk.upgrade`` request would execute. The fact needs no
privilege escalation and never changes the host. ``apk`` ships with Alpine, so
the standalone ``provision_apk.py --inventory inventory.json --present True``
prerequisite is an explicit no-op; the fact script only imports
``inventory_parser`` from it.

Run it with::

    uv run python examples/modules/apk/apk_apk_upgradable.py --inventory inventory.json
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

# The apk provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apk`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apk import inventory_parser

# The default simulation flags (the common upgrade plan).
AVAILABLE = False
NO_CACHE = False
NO_SCRIPTS = False


def is_alpine(host: Host) -> bool:
    """Allow only hosts whose static inventory family is ``Alpine``."""
    return host.family == "Alpine"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_alpine(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")

        upgradable = await gather_fact(
            hosts, ApkUpgradable, AVAILABLE, NO_CACHE, NO_SCRIPTS
        )
        # The flagged gather exercises --available, --no-cache and --no-scripts
        # on the simulation command, matching the flagged apk.upgrade request.
        upgradable_flagged = await gather_fact(hosts, ApkUpgradable, True, True, True)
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
        print(
            f"== {host.name}: apk.ApkUpgradable(available={AVAILABLE}, "
            f"no_cache={NO_CACHE}, no_scripts={NO_SCRIPTS}) =="
        )
        print(json.dumps(upgradable[host.name], indent=2))
        print(
            f"== {host.name}: apk.ApkUpgradable(available=True, "
            "no_cache=True, no_scripts=True) =="
        )
        print(json.dumps(upgradable_flagged[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
