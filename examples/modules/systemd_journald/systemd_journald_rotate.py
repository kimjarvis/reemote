# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Rotate active journal files with ``systemd_journald.rotate``.

Rotation is an explicit maintenance action, not a declarative state, so every
request yields ``journalctl --rotate`` and reports a change. The example runs a
dry plan followed by the real apply and flags the request ``sudo=True`` because
journal rotation requires root.

Replace the inline inventory with your own systemd hosts before running. The
offline pytest suite imports the script and builds its request but never connects
to these addresses.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_rotate.py
"""

import asyncio
import sys
from collections.abc import Generator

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
    systemd_journald,
    validate_inventory,
)

INVENTORY = [
    {
        "host": "web1",
        "family": "RedHat",
        "connection": {
            "address": "192.168.0.101",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
    {
        "host": "web2",
        "family": "RedHat",
        "connection": {
            "address": "192.168.0.224",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]


def is_systemd(host: Host) -> bool:
    """Skip hosts that do not run systemd."""
    return host.family != "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request one immediate rotation on each eligible host."""
    yield op(
        systemd_journald.rotate,
        name="Rotate active journal files",
        sudo=True,
        when=is_systemd,
    )


async def main() -> None:
    try:
        validate_inventory(INVENTORY)
        plans, _, _ = await run(INVENTORY, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        _, report, _ = await run(INVENTORY, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
