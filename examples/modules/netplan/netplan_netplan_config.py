# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``netplan.NetplanConfig`` fact on real Ubuntu hosts.

Read the target hosts from the inventory file named by ``--inventory`` (e.g.
``inventory.json``) and validate it up front with ``validate_inventory``. The
script materializes its entries with ``Host.from_inventory``, filters to the
``"Ubuntu"`` family (from ``SUPPORTED_FAMILIES`` in ``provision_netplan.py``;
netplan is Ubuntu's own network configuration generator, and Reemote previously
ran it on RedHat through EPEL but dropped that support), and gathers the fact
concurrently with ``gather_fact``. Every other family is skipped and never
contacted.

Three gathers are made: the whole merged document, one dotted key path that is
set (``network.version``), and one that is not (``network.no-such-key``) so the
``None`` answer for an unset key is visible too -- both are the same lookup the
``netplan get <key>`` CLI accepts.

The fact is read-only. Because ``/etc/netplan`` holds ``0600`` root-owned files,
the elevation is built into the fact rather than asked for by the caller: the
cheap ``netplan get || sudo -n netplan get`` probe runs first and a refusal
re-reads through the escalation tool the inventory selects. The answer is the
merged YAML *text* -- upstream ``netplan get`` speaks no JSON -- or ``None`` for
a host with no readable netplan configuration or an unset key.

This example assumes netplan is already provisioned -- run
``provision_netplan.py --inventory inventory.json --present True`` first (an
idempotent ``apt.packages`` request that installs ``netplan.io`` on a minimal
image and plans no change on a stock Ubuntu host); the script does not provision
it and only imports utility functions from that helper.

Every opened connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/netplan/netplan_netplan_config.py --inventory inventory.json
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
    NetplanConfig,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The netplan provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_netplan`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_netplan import SUPPORTED_FAMILIES, inventory_parser


def is_netplan_host(host: Host) -> bool:
    """``when`` guard: the host is in ``SUPPORTED_FAMILIES`` (Ubuntu only)."""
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
        hosts = [host for host in all_hosts if is_netplan_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("== Skipping non-Ubuntu hosts: " + ", ".join(skipped) + " ==")

        configs = await gather_fact(hosts, NetplanConfig)
        # The same fact answers a dotted key path, exactly as the CLI does.
        versions = await gather_fact(hosts, NetplanConfig, "network.version")
        # A missing dotted key answers None rather than raising.
        missing = await gather_fact(hosts, NetplanConfig, "network.no-such-key")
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

    for host in hosts:
        print(f"== {host.name}: netplan.NetplanConfig ==")
        print(configs[host.name] or "(no readable netplan configuration)")
        print(f"== {host.name}: netplan.NetplanConfig('network.version') ==")
        print(versions[host.name] or "(key not set)")
        print(f"== {host.name}: netplan.NetplanConfig('network.no-such-key') ==")
        print(missing[host.name] if missing[host.name] is not None else "(key not set)")


if __name__ == "__main__":
    asyncio.run(main())
