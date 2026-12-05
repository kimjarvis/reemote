# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy a Podman container and show fact-backed idempotence.

The inventory is read from ``inventory.json`` in the current working directory
and validated. ``deploy`` yields one
branch-free request: ``podman.container`` reads ``PodmanPs``, creates the named
container when absent and starts it when stopped. A second deployment is a
no-op once the container is running. Use ``force=True`` to recreate it, or
``start=False`` to stop it.

The example first runs with ``dry=True`` and prints the plan, then applies the
same deploy and prints the log. Rootful Podman normally needs ``sudo=True``;
remove that flag when Podman is rootless and owned by the inventory user.
``run`` closes the connections it opens.

Run it with::

    uv run python examples/modules/podman/podman_container.py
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
    """Ensure the demo container exists and is running."""
    yield op(
        podman.container,
        name="Deploy nginx container",
        container="reemote-nginx",
        image="docker.io/library/nginx:alpine",
        ports=("8080:80",),
        restart_policy="unless-stopped",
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
