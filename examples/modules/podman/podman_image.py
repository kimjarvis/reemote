# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pull a versioned Podman image and show tag-based idempotence.

The inventory is read from ``inventory.json`` in the current working directory
and validated. ``podman.image`` reads
``PodmanImages`` and pulls a non-latest tag only when it is absent, so the second
deployment normally reports no change. Use ``image="nginx:latest"`` to refresh
on every run, or ``force=True`` to force any image to be pulled again.

The example prints a dry-run plan and then applies the same branch-free deploy.
Rootful Podman normally needs ``sudo=True``; remove that flag for rootless
Podman owned by the inventory user. ``run`` closes its connections.

Run it with::

    uv run python examples/modules/podman/podman_image.py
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
    """Ensure the versioned nginx image is present."""
    yield op(
        podman.image,
        name="Pull nginx 1.27 image",
        image="docker.io/library/nginx:1.27-alpine",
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
