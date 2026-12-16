# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd.SystemdUnitStatus`` fact for one unit.

This reads a single fact over the real SSH transport:

1. Read and validate the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``).
2. Materialize the hosts and skip hosts outside ``SUPPORTED_FAMILIES``
   (``"Ubuntu"`` and ``"RedHat"``, imported from ``provision_systemd.py``),
   such as the OpenRC Alpine host, which has no ``systemctl``.
3. Gather every ``systemctl show`` property for ``UNIT`` with ``gather_fact``
   and print each host's property map as JSON.

``SystemdUnitStatus`` is the full companion to ``SystemdUnitProperties``:
values remain raw strings and multiline ``Exec*`` properties keep their embedded
newlines. A bare ``UNIT`` name gets ``.service`` appended. Pass
``user_mode=True`` to ``gather_fact`` for the login user's manager. This is a
manager/runtime fact, so it does not accept ``global_scope``.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this read-only fact example assumes it is present and does not
provision it or change the host.

Every host's connection is closed with ``aclose`` once the facts are gathered.
Run it with::

    uv run python examples/modules/systemd/systemd_systemd_unit_status.py --inventory inventory.json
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
    SystemdUnitStatus,
    gather_fact,
    validate_inventory,
)

# The systemd provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_systemd`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd import SUPPORTED_FAMILIES, inventory_parser

# The unit whose full status to read. A bare name gets ``.service`` appended.
UNIT = "httpd"


def is_supported(host: Host) -> bool:
    """Host-list filter: the host belongs to a family in ``SUPPORTED_FAMILIES``."""
    return host.family in SUPPORTED_FAMILIES


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        systemd_hosts = [host for host in hosts if is_supported(host)]
        skipped = [host.name for host in hosts if not is_supported(host)]
        if skipped:
            print(f"== Skipping non-systemd hosts: {', '.join(skipped)} ==")

        statuses = await gather_fact(systemd_hosts, SystemdUnitStatus, UNIT)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in systemd_hosts:
        print(f"== {host.name}: systemd.SystemdUnitStatus({UNIT}) ==")
        print(json.dumps(statuses[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
