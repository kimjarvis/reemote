# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd.SystemdUnitStatus`` fact for one unit.

This reads a single fact over the real SSH transport:

1. Read and validate ``inventory.json`` in the current working directory.
2. Materialize the hosts and skip Alpine, which uses OpenRC rather than systemd.
3. Gather every ``systemctl show`` property for ``UNIT`` with ``gather_fact``
   and print each host's property map as JSON.

``SystemdUnitStatus`` is the full companion to ``SystemdUnitProperties``:
values remain raw strings and multiline ``Exec*`` properties keep their embedded
newlines. A bare ``UNIT`` name gets ``.service`` appended. Pass
``user_mode=True`` to ``gather_fact`` for the login user's manager. This is a
manager/runtime fact, so it does not accept ``global_scope``.

Every host's connection is closed with ``aclose`` once the facts are gathered.
Run it with::

    uv run python examples/modules/systemd/systemd_systemd_unit_status.py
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

# The unit whose full status to read. A bare name gets ``.service`` appended.
UNIT = "httpd"


def is_systemd(host: Host) -> bool:
    """Skip the OpenRC ``Alpine`` host, where ``systemctl`` is absent."""
    return host.family != "Alpine"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        systemd_hosts = [host for host in hosts if is_systemd(host)]
        skipped = [host.name for host in hosts if not is_systemd(host)]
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
