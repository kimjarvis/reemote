# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gate a deploy on the Quadlet generator dry-running cleanly.

``quadlet.validate`` runs the located generator against a throwaway output
directory and, with ``strict=True``, fails the command on any diagnostic so broken
Quadlet syntax aborts the deploy before a ``daemon-reload`` reaches systemd. It
reads no state and never reports a change -- it is a check, not a mutation -- and
raises ``OperationError`` when no generator is installed.

Run it with::

    uv run python examples/modules/quadlet/quadlet_validate.py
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
    format_log,
    format_plan,
    op,
    quadlet,
    run,
    validate_inventory,
)

INVENTORY = [
    {
        "host": "quadlet1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.111",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]


def deploy(host: Host) -> Generator[OperationRequest]:
    """Lint the rootful Quadlet tree, failing the run on any diagnostic."""
    yield op(
        quadlet.validate,
        name="Lint the quadlet source tree",
        path="/etc/containers/systemd",
        strict=True,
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
        print(f"Quadlet validation failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
