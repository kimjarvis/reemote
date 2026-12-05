# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``incus.IncusInstances`` fact from a real inventory.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. Incus is not installed out of the
box on any demo family and is not reachable through the login user until it is
initialized, so this example
provisions it itself first: ``main`` awaits ``provision_incus`` from the
sibling ``provision_incus.py``, which installs the daemon and the client
(``incus`` and ``incus-client``), enables and starts the service, seeds the
daemon with the probe-gated ``incus admin init --minimal`` and adds the login
user to ``incus-admin`` -- the group the admin socket is group-readable by, which
is what lets this gather run unprivileged. No family guard filters the
inventory: Incus reaches every demo family, from its own repository on Ubuntu
and Alpine and from the Copr the project documents on Enterprise Linux.

``IncusInstances`` runs ``incus list --format json`` and returns a mapping from
instance name to the complete raw record, including containers and virtual
machines, status, type, profiles, own config/devices and expanded config/devices.
Pass ``project`` to ``gather_fact`` to read a non-default project. Empty or
malformed JSON reads as an empty mapping; a missing ``incus`` executable raises
``CommandNotFoundError`` rather than silently reporting no instances.

Every connection is closed with ``aclose`` in a ``finally`` block, and each
host's result is printed in inventory order as JSON.

Run it with::

    uv run python examples/modules/incus/incus_incus_instances.py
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
    gather_fact,
    validate_inventory,
)

# The Incus provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_incus`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_incus import provision_incus


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)

        # Incus is not installed out of the box on any demo family, so the
        # example provisions it itself before touching any Incus state (see
        # provision_incus.py).
        print("== Provisioning Incus (provision_incus.py) ==")
        await provision_incus(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        instances = await gather_fact(hosts, IncusInstances)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: incus.IncusInstances ==")
        print(json.dumps(instances[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
