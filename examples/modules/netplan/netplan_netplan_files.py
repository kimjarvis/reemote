# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``netplan.NetplanFiles`` fact on real Ubuntu hosts.

Read the target hosts from the inventory file named by ``--inventory`` (e.g.
``inventory.json``) and validate it up front with ``validate_inventory``. The
script materializes its entries with ``Host.from_inventory``, filters to the
``"Ubuntu"`` family (from ``SUPPORTED_FAMILIES`` in ``provision_netplan.py``;
netplan is Ubuntu's own network configuration generator, and Reemote previously
ran it on RedHat through EPEL but dropped that support), and gathers the
configuration file listing concurrently with ``gather_fact``. A second gather
points the same fact at ``/run/netplan``, netplan's root-owned runtime
directory, to show the ``path`` argument (the rendered backend units live under
``/run/systemd/network`` or ``/run/NetworkManager``; an unreadable directory
answers an empty list). Every other family is skipped and never contacted.

The fact runs a plain unprivileged ``find``: ``/etc/netplan`` itself is
world-readable even though the files inside it are ``0600``, so no elevation is
needed to see *which* files exist -- only to read them (that is
``NetplanFile``'s job). A missing directory is swallowed, so the answer is an
empty list rather than an error. Files are sorted, and because netplan merges
its drop-ins in lexicographic order the list is also the **merge order** --
which is why a managed drop-in is conventionally numbered higher than the
vendor's (``50-cloud-init.yaml`` here, ``60-eth0.yaml`` there). Note that
``.yml`` files are listed as *on disk* even though the generator only reads
``*.yaml``, so they are visible here and refused by ``netplan.config``.

This example assumes netplan is already provisioned -- run
``provision_netplan.py --inventory inventory.json --present True`` first (an
idempotent ``apt.packages`` request that installs ``netplan.io`` on a minimal
image and plans no change on a stock Ubuntu host); the script does not provision
it and only imports utility functions from that helper.

Every opened connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/netplan/netplan_netplan_files.py --inventory inventory.json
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
    NetplanFiles,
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

        # The default directory the netplan generator reads.
        configured = await gather_fact(hosts, NetplanFiles)
        # The same fact on another directory: netplan's root-owned runtime
        # directory, unreadable to the login user and so answered as empty.
        rendered = await gather_fact(hosts, NetplanFiles, "/run/netplan")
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
        print(f"== {host.name}: netplan.NetplanFiles ==")
        print(json.dumps(configured[host.name], indent=2))
        print(f"== {host.name}: netplan.NetplanFiles('/run/netplan') ==")
        print(json.dumps(rendered[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
