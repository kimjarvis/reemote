# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pull a base image with Podman to seed the build workflow.

The Docker Buildx builder this suite used to create (``buildx.builder``) has no
Podman equivalent -- Podman is daemonless and needs no builder instance. Its
place here is the step that actually feeds a build on Enterprise Linux: making the
base image available. ``provision_podman`` installs Podman first, then the deploy
pulls a pinned base image.

The inventory is read from ``inventory.json`` in the current working directory and
validated, then filtered to the ``Ubuntu`` and ``RedHat`` families this suite
supports; with no host of either family the example prints a notice and exits 0.
``podman.image`` reads ``PodmanImages`` and pulls a non-latest tag only when it is
absent, so a second apply normally reports no change. Rootful Podman normally needs
``sudo=True``; remove that flag for rootless Podman. The example prints a dry-run
plan and then applies one branch-free request; ``run`` closes its connections.

Run it with::

    uv run python examples/modules/buildx/buildx_builder.py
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
    podman,
    run,
    validate_inventory,
)

# The podman provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_podman`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_podman import provision_podman

SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the pinned base image the build starts from is present."""
    yield op(
        podman.image,
        name="Pull alpine base image",
        image="docker.io/library/alpine:3.20",
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        inventory = [e for e in inventory if e.get("family") in SUPPORTED_FAMILIES]
        if not inventory:
            print("== No Ubuntu/RedHat host in the inventory; nothing to do ==")
            return
        await provision_podman(inventory)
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
        print(f"Podman deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
