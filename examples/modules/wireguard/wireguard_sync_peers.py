# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: sync peer changes with ``wireguard.sync_peers``.

The script reads and validates ``inventory.json``, builds a branch-free deploy
that synchronizes ``wg0`` peers, and runs reemote's two-phase model over real
SSH. The operation is a no-op unless the interface is active, its configuration
exists and the live peer table differs from the configurable peer fields in
``/etc/wireguard/wg0.conf``. On drift it runs ``wg syncconf`` against the output
of ``wg-quick strip``, applying peer updates without restarting the tunnel.

Address, listen-port and MTU changes still require a ``wg-quick@wg0`` restart;
this operation deliberately handles peer-only drift. The example guards on
Ubuntu and RedHat and uses ``sudo=True``. Edit ``inventory.json`` to target your
own machines before running it.

Run it with::

    uv run python examples/modules/wireguard/wireguard_sync_peers.py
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
    op,
    run,
    validate_inventory,
    wireguard,
)


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families whose wg-quick unit uses systemd."""
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Synchronize peer-only drift without restarting an active tunnel."""
    yield op(
        wireguard.sync_peers,
        name="Sync wg0 peers",
        interface="wg0",
        sudo=True,
        when=is_systemd_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
