# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage ``wg-quick@wg0.service`` with ``wireguard.manage_service``.

The script reads and validates ``inventory.json``, builds a branch-free deploy
that starts and enables the wg0 systemd unit, and runs reemote's two-phase model
over real SSH. The operation reads the unit's active and enabled state and
yields only the commands needed to reach the request. Set ``running=False`` or
``enabled=False`` to stop or disable the unit; set ``restarted=True`` to
restart an active interface, or start it when inactive.

The example guards on Ubuntu and RedHat because it manages a systemd unit, and
uses ``sudo=True``. Edit ``inventory.json`` to target your own machines before
running it. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/wireguard/wireguard_manage_service.py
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
    """Start wg0 and enable it at boot, idempotently."""
    yield op(
        wireguard.manage_service,
        name="Start wg0",
        interface="wg0",
        enabled=True,
        running=True,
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
