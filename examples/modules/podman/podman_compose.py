# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy a Podman Compose project from target-side files.

The inventory is read from ``inventory.json`` in the current working directory
and validated. The compose files must
already exist under ``/srv/reemote-compose`` on each host. ``podman.compose`` is
stateless and always invokes ``podman compose up -d``; Compose itself skips
services whose definitions have not changed. Set ``present=False`` to run
``down`` instead, optionally with ``remove_volumes=True``.

The example prints a dry-run plan and then applies the same branch-free deploy.
Rootful Podman normally needs ``sudo=True``; remove that flag for rootless
Podman. ``run`` closes its SSH connections.

Run it with::

    uv run python examples/modules/podman/podman_compose.py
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
    """Bring the demo Compose project up in detached mode."""
    yield op(
        podman.compose,
        name="Deploy demo Compose project",
        project_directory="/srv/reemote-compose",
        project_name="reemote-demo",
        pull="missing",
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
