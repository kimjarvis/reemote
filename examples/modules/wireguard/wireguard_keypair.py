# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: preserve or create a keypair with ``wireguard.ensure_keypair``.

The script reads and validates ``inventory.json``, builds a branch-free deploy
that ensures ``/etc/wireguard/wg0.key`` exists, and runs reemote's two-phase
model over real SSH. The operation validates the private-key file and reconciles
its ``root:root`` ownership and mode ``0600``; only an absent file is generated
under ``umask 077`` and published with an atomic no-replace link. A live public
key without its private file is an error, not a reason to rotate the key. A second
apply therefore reports no change instead of locking out peers.

The example guards on Ubuntu and RedHat and flags the request ``sudo=True``.
Edit ``inventory.json`` to target your own machines before running it. ``run``
closes every connection it opens.

Run it with::

    uv run python examples/modules/wireguard/wireguard_keypair.py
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
    """Ensure the wg0 key exists without ever rotating an existing key."""
    yield op(
        wireguard.ensure_keypair,
        name="Ensure wg0 keypair",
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
