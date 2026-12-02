# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: enable and start the Fluent Bit service on real hosts.

``fluent_bit.service`` selects systemd or OpenRC from the host's init-system
fact. It yields only state changes: this request starts a stopped service and
enables it at boot, while an already-active enabled service yields nothing.
``restarted=True`` can request an explicit restart of an already-running service.

The example prints a dry-run plan and then applies it. Fluent Bit must already
be installed and its service unit or OpenRC script must exist. ``run`` closes its
SSH connections, and the pytest suite never executes this script against the
network.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_service.py
"""

import asyncio
from collections.abc import Generator

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    fluent_bit,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

INVENTORY = [
    {
        "host": "web1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.101",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
    {
        "host": "web2",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.102",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure Fluent Bit is running and enabled at boot."""
    yield op(
        fluent_bit.service,
        name="Enable and start Fluent Bit",
        service="fluent-bit",
        running=True,
        enabled=True,
        sudo=True,
    )


async def main() -> None:
    try:
        validate_inventory(INVENTORY)
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None

        plans, report, _hosts = await run(INVENTORY, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Fluent Bit service management failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
