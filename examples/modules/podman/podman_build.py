# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Build and tag a Podman image from a target-side context directory.

The inventory is read from ``inventory.json`` in the current working directory
and validated. The context and its
Containerfile must already exist under ``/srv/reemote-build`` on each host.
``podman.build`` reads ``PodmanImages`` and skips the build when every requested
tag exists; ``force=True`` rebuilds regardless. Without tags it always builds.

The example prints a dry-run plan and then applies one branch-free request.
Rootful Podman normally needs ``sudo=True``; remove that flag for rootless
Podman. ``run`` closes the SSH connections it opens.

Run it with::

    uv run python examples/modules/podman/podman_build.py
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
    podman,
    run,
    validate_inventory,
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Build the demo image when its versioned tag is absent."""
    yield op(
        podman.build,
        name="Build demo image",
        path="/srv/reemote-build",
        tags=("localhost/reemote-demo:1.0",),
        build_args=(("VERSION", "1.0"),),
        pull=True,
        sudo=True,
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
        print(f"Podman deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
