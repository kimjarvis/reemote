# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.UserLingerEnabled`` fact over SSH.

This is a *usage* example, not part of the library. It asks ``loginctl show-user
<user> -p Linger --value`` on every host and returns a bool per host -- whether
that user's systemd ``--user`` manager survives logout. A rootless Quadlet service
runs in that manager, so lingering must be enabled (``loginctl enable-linger``) for
the containers to keep running without an active SSH session; check this before
writing units to a rootless path. The user name is passed as the fact's
``process`` argument through ``gather_fact``.

The inventory is read from ``inventory.json`` in the current working directory;
connections are closed with ``aclose`` once gathered.

Run it with::

    uv run python examples/modules/quadlet/quadlet_user_linger_enabled.py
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
    UserLingerEnabled,
    gather_fact,
    validate_inventory,
)

# The user whose linger state to check (the inventory login user, typically).
LINGER_USER = "kjarvis"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        linger = await gather_fact(hosts, UserLingerEnabled, LINGER_USER)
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

    for host in hosts:
        state = "enabled" if linger[host.name] else "disabled"
        print(f"== {host.name}: quadlet.UserLingerEnabled({LINGER_USER}) ==")
        print(f"linger {state}")


if __name__ == "__main__":
    asyncio.run(main())
