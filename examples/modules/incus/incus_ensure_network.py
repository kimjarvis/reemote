# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure an Incus network on real SSH hosts.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. This example
provisions Incus itself first: ``main`` awaits
``provision_incus`` from the sibling ``provision_incus.py``, which installs the
daemon and the client (``incus`` and ``incus-client``), enables and starts the
service, seeds the daemon with the probe-gated ``incus admin init --minimal``
and adds the login user to ``incus-admin``, so the daemon is reachable and the
inventory user may drive it. Incus ships in the Ubuntu and Alpine repositories
and, for Enterprise Linux (where neither the base repositories nor EPEL carry an
``incus`` RPM), in the Copr the Incus project documents, and every step is
idempotent: a host that already carries an initialized Incus plans no change.

``incus.ensure_network`` reads ``IncusNetworks``. A missing network is created
with ``incus network create`` using the requested type and config; an existing
network updates only explicitly requested config keys whose values differ.
Unrequested keys and the existing network type are left untouched. This example
uses a bridge on the private documentation subnet ``10.250.0.0/24`` with NAT;
choose a subnet that does not overlap your real routing before applying.

The branch-free deploy yields the same elevated request twice. During prepare,
where nothing is sent, both requests may plan changes; during apply, the first
creation is visible to the second through the fresh per-step fact cache, so the
second reports no change. ``main`` prints a dry-run plan followed by the real
apply log. The apply creates or updates a network and may affect connectivity,
so review the plan first. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/incus/incus_ensure_network.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    incus,
    op,
    run,
    validate_inventory,
)

# The Incus provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_incus`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_incus import provision_incus

NETWORK_NAME = "reemote-example"
CONFIG = (("ipv4.address", "10.250.0.1/24"), ("ipv4.nat", "true"))


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the example network twice without branching on mutable state."""
    yield op(
        incus.ensure_network,
        name="Ensure example network",
        network_name=NETWORK_NAME,
        config=CONFIG,
        sudo=True,
    )
    yield op(
        incus.ensure_network,
        name="Ensure example network (again)",
        network_name=NETWORK_NAME,
        config=CONFIG,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)

        # Incus is not installed out of the box on any demo family, so the
        # example provisions it itself before touching any Incus state (see
        # provision_incus.py).
        print("== Provisioning Incus (provision_incus.py) ==")
        await provision_incus(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        _, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
