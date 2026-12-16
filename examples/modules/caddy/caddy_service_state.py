# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``caddy.CaddyServiceState`` from the systemd hosts in the inventory.

The Caddy-specific fact delegates to the shared systemd active-state fact after
normalizing the unit name. The script reads the inventory file named by
``--inventory``, prints each host's state in inventory order and closes all
connections in a finally block.

The gather assumes Caddy is already present: run the standalone
``provision_caddy.py --inventory inventory.json --present True`` first. This
example does not provision Caddy and makes no host changes, so it needs no
cleanup. The delegated probe runs ``systemctl show``, which the ``Alpine`` hosts
do not ship: they boot OpenRC, where the unit has no active state. ``gather_fact``
takes no ``when`` guard, so those hosts are filtered out of the host list before
the gather and reported as skipped, rather than failing the run with
``systemctl: not found``.

Run it with::

    uv run python examples/modules/caddy/caddy_service_state.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CaddyServiceState,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import inventory_parser


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families whose Caddy unit is managed by systemd.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, where ``systemctl`` is absent.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    all_hosts: list[Host] = []
    results = {}
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd_host(host)]
        skipped = [host.name for host in all_hosts if not is_systemd_host(host)]
        if skipped:
            print("== Skipped (when guard is_systemd_host): " + ", ".join(skipped) + " ==")
        results = await gather_fact(hosts, CaddyServiceState)
        for host in hosts:
            print(json.dumps({host.name: results[host.name]}))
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
        await asyncio.gather(*(host.aclose() for host in all_hosts))


if __name__ == "__main__":
    asyncio.run(main())
