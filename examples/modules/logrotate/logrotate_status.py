# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather logrotate's last-rotation state from a real inventory.

This is a *usage* example, not part of the library. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``), validated up front
with ``validate_inventory``, and its host list is printed. ``LogrotateStatus``
parses ``/var/lib/logrotate/status`` into log paths and normalized timestamps,
skipping the version header and malformed rows. Connections are closed in a
``finally`` block. The example assumes logrotate is already provisioned on every
host: run the standalone ``provision_logrotate.py --inventory inventory.json
--present True`` first. The module never installs its tool, so this example does
not provision it. The fact reads the state file without elevation, so on hosts
where it is root-only (including the demo fleet) the result is an empty mapping;
where it is readable the timestamps are populated.

Run it with::

    uv run python examples/modules/logrotate/logrotate_status.py --inventory inventory.json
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
    LogrotateStatus,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The logrotate provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_logrotate`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_logrotate import inventory_parser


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
        results = await gather_fact(hosts, LogrotateStatus)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # Host-level failures are typed errors naming the host and command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: logrotate.LogrotateStatus ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
