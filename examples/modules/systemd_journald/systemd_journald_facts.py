# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the four ``systemd_journald`` facts on Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
validates it up front with ``validate_inventory`` before any host is
materialized. The script keeps only the Ubuntu and RedHat hosts because the
module is supported on the families ``SUPPORTED_FAMILIES`` lists: the OpenRC
Alpine host has no systemd-journald. Hosts in other families are named on a
``== Skipped ... ==`` line and never connected.

**Host prerequisite.** systemd-journald ships in the baseline ``systemd``
package on Ubuntu and RedHat, so there is no supporting software to install:
the standalone ``provision_systemd_journald.py --inventory inventory.json
--present True`` is an explicit no-op. This example does not provision it and
only imports utility functions from that script.

The script gathers ``JournaldConfig``, ``JournaldDiskUsage``,
``JournaldStorageMode`` and ``JournaldVerifyStatus`` concurrently for each
supported host and prints the results as JSON. The facts are read-only and need
no elevation. Every connection is closed with ``aclose`` in a ``finally`` block.
The offline pytest suite imports this script but never opens its SSH
connections.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_facts.py --inventory inventory.json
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
    JournaldConfig,
    JournaldDiskUsage,
    JournaldStorageMode,
    JournaldVerifyStatus,
    gather_fact,
    validate_inventory,
)

# The systemd_journald provisioning helper sits beside this script; add its
# directory to sys.path so ``import provision_systemd_journald`` resolves
# whether the example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd_journald import SUPPORTED_FAMILIES, inventory_parser

FACTS = (
    JournaldConfig,
    JournaldDiskUsage,
    JournaldStorageMode,
    JournaldVerifyStatus,
)


def is_supported(host: Host) -> bool:
    """Host-list filter: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact.
    ``gather_fact`` takes no ``when`` parameter, so the predicate filters the
    host list before the fan-out -- the direct equivalent of a driver-side skip.
    These are the families ``provision_systemd_journald.py`` supports; the
    OpenRC Alpine host has no systemd-journald, so it is never contacted.
    """
    return host.family in SUPPORTED_FAMILIES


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
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if not is_supported(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): "
                + ", ".join(skipped)
                + " =="
            )
        results = {fact.__name__: await gather_fact(hosts, fact) for fact in FACTS}
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name} ==")
        payload = {name: values[host.name] for name, values in results.items()}
        print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
