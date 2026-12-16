# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``incus.IncusInstances`` fact from a real inventory.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Incus is already provisioned on the hosts: run the standalone
``provision_incus.py --inventory inventory.json --present True`` first. This
example does not provision Incus itself and only imports utility functions from
that script. No family guard filters the inventory: Incus reaches every demo
family, from the Ubuntu and Alpine repositories and from the Copr the project
documents on Enterprise Linux.

``IncusInstances`` runs ``incus list --format json`` and returns a mapping from
instance name to the complete raw record, including containers and virtual
machines, status, type, profiles, own config/devices and expanded config/devices.
The example gathers twice: once for the default project (no ``--project`` flag)
and once with ``project="default"`` to exercise the fact's project flag. Empty or
malformed JSON reads as an empty mapping; a missing ``incus`` executable raises
``CommandNotFoundError`` rather than silently reporting no instances.

Every connection is closed with ``aclose`` in a ``finally`` block, and each
host's result is printed in inventory order as JSON.

Run it with::

    uv run python examples/modules/incus/incus_incus_instances.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    IncusInstances,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The Incus provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_incus`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_incus import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        hosts = [Host.from_inventory(entry) for entry in inventory]
        instances = await gather_fact(hosts, IncusInstances)
        project_instances = await gather_fact(
            hosts, IncusInstances, project="default"
        )
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: incus.IncusInstances ==")
        print(json.dumps(instances[host.name], indent=2))
        print(f"== {host.name}: incus.IncusInstances (project=default) ==")
        print(json.dumps(project_instances[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
