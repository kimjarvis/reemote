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

**Host prerequisite.** ``loginctl show-user admin`` on a host with no ``admin``
account exits non-zero, so the script first awaits ``provision_quadlet`` from the
sibling ``provision_quadlet.py`` -- which creates the ``admin`` user and enables
its lingering -- before gathering. The check itself is unprivileged (any user may
query linger state over ``loginctl``), so no privilege section is attached here.
Provisioning is the only elevated step in the script, and the helper spells that
elevation per OS family -- ``doas`` on a stock Alpine image, which ships no
``sudo`` at all -- so it converges on all three families.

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
    PrivilegeError,
    UserLingerEnabled,
    gather_fact,
    validate_inventory,
)

# The Quadlet provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_quadlet`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import QUADLET_USER, provision_quadlet

# The user whose linger state to check (the rootless-Quadlet principal
# provision_quadlet.py creates).
LINGER_USER = QUADLET_USER


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Create the admin user and enable its lingering first, so the linger
        # query below addresses a real account (see provision_quadlet.py).
        print(f"== Provisioning the '{LINGER_USER}' quadlet user (provision_quadlet.py) ==")
        await provision_quadlet(inventory)

        hosts = [Host.from_inventory(entry) for entry in inventory]
        linger = await gather_fact(hosts, UserLingerEnabled, LINGER_USER)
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
        state = "enabled" if linger[host.name] else "disabled"
        print(f"== {host.name}: quadlet.UserLingerEnabled({LINGER_USER}) ==")
        print(f"linger {state}")


if __name__ == "__main__":
    asyncio.run(main())
