# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: read one netplan file's raw text with ``netplan.NetplanFile``.

Read the target hosts from the inventory file named by ``--inventory`` (e.g.
``inventory.json``) and validate it up front with ``validate_inventory``. The
script materializes its entries with ``Host.from_inventory``, filters to the
``"Ubuntu"`` family (from ``SUPPORTED_FAMILIES`` in ``provision_netplan.py``;
netplan is Ubuntu's own network configuration generator, and Reemote previously
ran it on RedHat through EPEL but dropped that support), and every other family
is skipped and never contacted. It first gathers ``NetplanFiles`` to learn which
drop-ins each host has, then reads the **last** file per host -- the
highest-numbered one, i.e. the drop-in that wins where two files set the same
key -- with ``NetplanFile.process``. It also reads a known-missing path so the
``None`` answer for an absent file is visible. The path differs per host, so the
reads are awaited together with ``asyncio.gather`` rather than through
``gather_fact``, which takes one shared fact argument.

The fact answers the raw YAML text of one file (``str``), or ``None`` when the
file does not exist. A marker distinguishes the three states the shell can
report -- missing, present-but-unreadable, present-and-read -- and an empty file
reads as ``""`` rather than ``None``. Because netplan files are ``0600`` and
root-owned, a login user normally gets the unreadable marker; the fact then
re-reads the same compound through the escalation tool the inventory selects, so
this gather works over an unprivileged SSH login. A host that cannot elevate at
all reports the file as absent: content the reading identity cannot see is
exactly what ``netplan.config`` cannot compare against, so it would write.

This example assumes netplan is already provisioned -- run
``provision_netplan.py --inventory inventory.json --present True`` first (an
idempotent ``apt.packages`` request that installs ``netplan.io`` on a minimal
image and plans no change on a stock Ubuntu host); the script does not provision
it and only imports utility functions from that helper.

Every opened connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/netplan/netplan_netplan_file.py --inventory inventory.json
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
    NetplanFile,
    NetplanFiles,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# A path that no example stages: reading it shows NetplanFile's absent answer.
MISSING_PATH = "/etc/netplan/99-reemote-missing.yaml"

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

        paths = await gather_fact(hosts, NetplanFiles)
        targets = [(host, paths[host.name][-1]) for host in hosts if paths[host.name]]
        contents = await asyncio.gather(
            *(NetplanFile.process(host, path) for host, path in targets)
        )
        read_back = {
            host.name: (path, content)
            for (host, path), content in zip(targets, contents)
        }
        missing = await gather_fact(hosts, NetplanFile, MISSING_PATH)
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
        print(f"== {host.name}: netplan.NetplanFile ==")
        if host.name in read_back:
            path, content = read_back[host.name]
            print(f"  {path}:", end=" ")
            print(content if content is not None else "(unreadable)")
        else:
            print("  (no netplan files to read)")
        print(f"  {MISSING_PATH}: {missing[host.name]!r}")


if __name__ == "__main__":
    asyncio.run(main())
