# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable persistent journal storage with ``systemd_journald.persistent``.

The operation reconciles ``/var/log/journal`` to ``root:systemd-journal`` mode
``2755``, manages a dedicated ``Storage=persistent`` drop-in, restarts journald
when that configuration changes, and flushes runtime logs into persistent storage.
A repeated request is a no-op once the dedicated drop-in, directory metadata and
effective storage setting are correct. A later drop-in that overrides the managed
`Storage=` value raises `ValueError` so the conflict is visible rather than silent.

This changes system logging state and removes no existing files when enabled.
Flag the request ``sudo=True`` because the directory, drop-in and service mutation
all require root. Replace the inline inventory with your own systemd hosts before
running; the offline pytest suite never connects to these addresses.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_persistent.py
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
    """Enable persistent storage twice to show convergence."""
    yield op(
        systemd_journald.persistent,
        name="Enable persistent journal storage",
        enabled=True,
        sudo=True,
        when=is_systemd,
    )
    yield op(
        systemd_journald.persistent,
        name="Re-enable persistent journal storage (no-op)",
        enabled=True,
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
