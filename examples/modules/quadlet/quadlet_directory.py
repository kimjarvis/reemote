# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a rootless Quadlet source directory exists with the right owner.

``quadlet.directory`` creates the generator source directory when absent and
re-applies only the mode/ownership that differs, so a repeat deploy converges.
For a rootless Quadlet the tree lives under the user's ``~/.config`` and is
owned by that user, so no escalation is needed here; pass ``sudo=True`` for a
rootful ``/etc/containers/systemd`` directory.

Run it with::

    uv run python examples/modules/quadlet/quadlet_directory.py
"""

import asyncio
import json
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
    quadlet,
    run,
    validate_inventory,
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Prepare the login user's Quadlet tree, owned by that user."""
    yield op(
        quadlet.directory,
        name="Prepare the user quadlet directory",
        path="/home/kjarvis/.config/containers/systemd",
        mode="0755",
        owner="kjarvis",
        group="kjarvis",
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, report, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Quadlet directory deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
