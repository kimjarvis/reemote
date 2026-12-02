# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure an Incus profile and its devices on real SSH hosts.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. This example does not install or
initialize Incus: target only hosts where the inventory user has permission to
manage Incus. No family guard filters the inventory.

``incus.ensure_profile`` reads ``IncusProfiles``. A missing profile is created
before its config and devices are applied. An existing profile reconciles only
drifted requested config keys and device properties; stale keys and devices are
preserved. Devices are nested tuple pairs whose properties include ``type``,
which Incus requires as a positional argument to ``profile device add``. This
example sets a CPU limit and adds a NIC attached to ``incusbr0``.

The branch-free deploy yields the same elevated request twice. During prepare,
where nothing is sent, both requests may plan changes; during apply, the first
request's mutations are visible to the second through the fresh per-step fact
cache, so the second reports no change. ``main`` prints a dry-run plan followed
by the real apply log. The apply creates or updates a profile and changes every
instance using it, so review the plan first. ``run`` closes every connection.

Run it with::

    uv run python examples/modules/incus/incus_ensure_profile.py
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
    incus,
    op,
    run,
    validate_inventory,
)

PROFILE_NAME = "reemote-example"
CONFIG = (("limits.cpu", "2"),)
DEVICES = (("eth0", (("type", "nic"), ("network", "incusbr0"))),)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the example profile twice without branching on mutable state."""
    yield op(
        incus.ensure_profile,
        name="Ensure example profile",
        profile_name=PROFILE_NAME,
        config=CONFIG,
        devices=DEVICES,
        sudo=True,
    )
    yield op(
        incus.ensure_profile,
        name="Ensure example profile (again)",
        profile_name=PROFILE_NAME,
        config=CONFIG,
        devices=DEVICES,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        _, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
