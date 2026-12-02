# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather ``pam_u2f.PamServiceU2fRule`` for the sudo PAM stack.

The script reads and validates ``inventory.json`` and checks for an active
``auth`` rule naming ``pam_u2f.so`` in ``/etc/pam.d/sudo``. Comments and rules
for other PAM module types do not count. The fact is read-only; connections
close in ``finally``.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_service_rule.py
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
    PamServiceU2fRule,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        enabled = await gather_fact(hosts, PamServiceU2fRule, service="sudo", sudo=True)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: PamServiceU2fRule ==")
        print(json.dumps(enabled[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
