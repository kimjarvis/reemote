# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install WireGuard tools with ``wireguard.install_wireguard``.

The script reads and validates ``inventory.json``, builds a branch-free deploy
that installs the WireGuard userspace tools and enables IPv4 forwarding, then
runs the two-phase model over real SSH: first ``dry=True`` to print the plan,
then the apply to print the command log. The operation selects apt-get, dnf or
apk on the target and yields commands only for missing tools or disabled
forwarding, so a converged host is a no-op.

The example guards on Ubuntu and RedHat because the rest of the WireGuard
examples manage the systemd ``wg-quick@`` unit. Edit ``inventory.json`` to
target your own machines before running it. ``run`` closes every connection it
opens.

Run it with::

    uv run python examples/modules/wireguard/wireguard_install.py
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
    """Install WireGuard and enable routing, without branching on host facts."""
    yield op(
        wireguard.install_wireguard,
        name="Install WireGuard",
        ip_forward=True,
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
