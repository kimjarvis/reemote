# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``sysctl_d.SysctlDropInFiles`` from real hosts on Ubuntu and RedHat.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
validates it up front with ``validate_inventory`` before any host is
materialized. The script keeps only the Ubuntu and RedHat hosts because the
module is supported on the families ``SUPPORTED_FAMILIES`` lists; hosts in other
families, such as Alpine, are named on an ``== Skipped ... ==`` line and never
connected.

**Host prerequisite.** ``sysctl`` ships in the baseline ``procps`` or
``procps-ng`` package on Ubuntu and RedHat, so there is no supporting software
to install: the standalone ``provision_sysctl_d.py --inventory inventory.json
--present True`` is an explicit no-op. This example does not provision it and
only imports utility functions from that script.

The script fans the read-only fact out with ``gather_fact`` once per directory
-- the default ``/etc/sysctl.d`` and the non-default ``/run/sysctl.d``, exercising
the fact's optional ``path`` parameter -- and prints results in inventory order
as JSON; listing these directories needs no elevation. Every connection is
closed in ``finally``; the pytest suite uses ``SimulatedHost`` instead and never
opens a network connection.

Only direct ``*.conf`` children are listed, sorted by path. Missing directories
and non-configuration files contribute no entries. Use this fact to inspect the
allowlist consumed by ``sysctl_d.prune``.

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_drop_in_files.py --inventory inventory.json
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
    SysctlDropInFiles,
    gather_fact,
    validate_inventory,
)

# The sysctl_d provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_sysctl_d`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_sysctl_d import SUPPORTED_FAMILIES, inventory_parser

DIRECTORIES = ("/etc/sysctl.d", "/run/sysctl.d")


def is_supported(host: Host) -> bool:
    """Host-list filter: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact.
    ``gather_fact`` takes no ``when`` parameter, so the predicate filters the
    host list before the fan-out -- the direct equivalent of a driver-side skip.
    These are the families ``provision_sysctl_d.py`` supports; Alpine is never
    contacted.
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
        results = {
            path: await gather_fact(hosts, SysctlDropInFiles, path)
            for path in DIRECTORIES
        }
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
        for path in DIRECTORIES:
            print(f"== {host.name}: SysctlDropInFiles({path}) ==")
            print(json.dumps(results[path][host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
