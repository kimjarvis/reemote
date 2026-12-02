# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure an Incus container on real SSH hosts.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. This example does not install or
initialize Incus: target only hosts where the inventory user has permission to
manage Incus and the configured image server is reachable. No family guard
filters the inventory.

``incus.ensure_instance`` reads ``IncusInstances``. A missing instance is launched
from the requested image with profiles and config; ``vm=True`` selects a virtual
machine instead of a container. ``running=False`` instead uses ``incus init`` so
the instance is created stopped without a launch-then-stop sequence. For an
existing instance the operation reconciles requested config keys and power state
only: image, container/VM type and profile drift are deliberately not destructive,
and stale config keys are preserved. This example ensures a running
``images:debian/13`` container using the ``default`` profile.

The branch-free deploy yields the same elevated request twice. During prepare,
where nothing is sent, both requests may plan changes; during apply, the first
launch is visible to the second through the fresh per-step fact cache, so the
second reports no change. ``main`` prints a dry-run plan followed by the real
apply log. The apply downloads an image and creates or updates an instance, so
review the plan first. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/incus/incus_ensure_instance.py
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

INSTANCE_NAME = "reemote-example"
IMAGE = "images:debian/13"
PROFILES = ("default",)
CONFIG = (("limits.cpu", "2"),)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the example container twice without branching on mutable state."""
    yield op(
        incus.ensure_instance,
        name="Ensure example instance",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
        sudo=True,
    )
    yield op(
        incus.ensure_instance,
        name="Ensure example instance (again)",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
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
