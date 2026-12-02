# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Flush runtime journals with ``systemd_journald.flush``.

Flushing is an explicit synchronization action, not a declarative state, so every
request yields ``journalctl --flush`` and reports a change. It is useful after
persistent storage is mounted or enabled. The request is flagged ``sudo=True``
because flushing journal data requires root.

Replace the inline inventory with your own systemd hosts before running. The
offline pytest suite imports the script and builds its request but never connects
to these addresses.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_flush.py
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
    """Request one immediate flush on each eligible host."""
    yield op(
        systemd_journald.flush,
        name="Flush runtime journals to persistent storage",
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
