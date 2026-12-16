# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``sysctl_d.SysctlDropInConfig`` from real hosts on Ubuntu and RedHat.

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

The script gathers two drop-ins concurrently with ``gather_fact`` -- the
conventional example ``50-network.conf`` and an absent path that demonstrates
the empty ``{}`` result -- and prints the parsed ``key -> string value`` mapping
in inventory order. Reading a config file needs no elevation. Every connection
is closed in ``finally``; the offline suite injects ``SimulatedHost`` and never
connects.

Whole-line ``#``/``;`` comments and malformed rows are ignored. Inline ``#`` and
``;`` characters remain part of values, and the last duplicate assignment wins.
An absent file returns ``{}``. Compare this fact with ``SysctlEffective`` to
inspect configured-versus-runtime drift.

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_drop_in_config.py --inventory inventory.json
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
    SysctlDropInConfig,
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

CONFIG_PATH = "/etc/sysctl.d/50-network.conf"
MISSING_PATH = "/etc/sysctl.d/00-reemote-example-missing.conf"
PATHS = (CONFIG_PATH, MISSING_PATH)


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
            path: await gather_fact(hosts, SysctlDropInConfig, path)
            for path in PATHS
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
        for path in PATHS:
            print(f"== {host.name}: SysctlDropInConfig({path}) ==")
            print(json.dumps(results[path][host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
