# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure an Incus network on real SSH hosts.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. This example does not install or
initialize Incus: target only hosts where the inventory user has permission to
manage Incus. No family guard filters the inventory.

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
