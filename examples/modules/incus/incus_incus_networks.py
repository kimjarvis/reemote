# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``incus.IncusNetworks`` fact from a real inventory.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. This example
provisions Incus itself first: ``main`` awaits
``provision_incus`` from the sibling ``provision_incus.py``, which installs the
daemon and the client (``incus`` and ``incus-client``), enables and starts the
service, seeds the daemon with the probe-gated ``incus admin init --minimal``
and adds the login user to ``incus-admin`` -- the group the admin socket is
group-readable by, which is what lets this gather run unprivileged. Incus ships
in the Ubuntu and Alpine repositories and, for Enterprise Linux (where neither
the base repositories nor EPEL carry an ``incus`` RPM), in the Copr the Incus
project documents, and every step is idempotent: a host that already carries an
initialized Incus plans no change and sends nothing.

``IncusNetworks`` runs ``incus network list --format json`` and returns a mapping
from network name to the raw Incus record, including managed/unmanaged networks,
type, status, state, config, cluster locations and connected resources. Pass
``project`` to ``gather_fact`` to read a non-default project. Empty or malformed
JSON reads as an empty mapping; a missing ``incus`` executable raises
``CommandNotFoundError``.

Every connection is closed with ``aclose`` in a ``finally`` block, and each
host's result is printed in inventory order as JSON.

Run it with::

    uv run python examples/modules/incus/incus_incus_networks.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    IncusNetworks,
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
        networks = await gather_fact(hosts, IncusNetworks)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: incus.IncusNetworks ==")
        print(json.dumps(networks[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
