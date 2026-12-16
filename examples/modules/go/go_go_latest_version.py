# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``go.GoLatestVersion`` fact on real hosts.

Read and validate the inventory file named by ``--inventory`` (e.g.
``inventory.json``), then gather the latest published version of one module
across every inventory host with ``gather_fact``. The module is a constant
because a fact request must be identical across hosts and phases.

Unlike local go facts, a registry read is checked: an unreachable proxy or a
module lookup failure raises ``CommandError`` instead of pretending the host is
current. A successful response without a version reads ``None``. The query is
module-based, so this example asks for ``golang.org/x/tools`` rather than its
``cmd/stringer`` command package. This example assumes go is already provisioned
on every host: run the standalone
``provision_go.py --inventory inventory.json --present True`` first. It does
not provision go itself -- it only imports the shared ``inventory_parser``
utility from the helper -- and it leaves the supporting software installed.

Run it with::

    uv run python examples/modules/go/go_go_latest_version.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GoLatestVersion,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The go provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_go`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_go import inventory_parser

MODULE = "golang.org/x/tools"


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
        versions = await gather_fact(hosts, GoLatestVersion, MODULE)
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
        print(f"== {host.name}: go.GoLatestVersion({MODULE}) ==")
        print(json.dumps(versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
