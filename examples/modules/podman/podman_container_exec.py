# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a command inside an existing Podman container on every deployment.

The inventory is read from ``inventory.json`` in the current working directory
and validated. The container
``reemote-nginx`` must already exist and be running. ``podman.container_exec``
is stateless and always executes the command. A string runs through ``sh -c``
inside the container; a tuple is passed as explicit argv without a shell.

The example prints a dry-run plan and then applies one branch-free request.
Rootful Podman normally needs ``sudo=True``; remove that flag for rootless
Podman. ``run`` closes its SSH connections.

Run it with::

    uv run python examples/modules/podman/podman_container_exec.py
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
    """Print the container's nginx version on each deployment."""
    yield op(
        podman.container_exec,
        name="Check nginx version in container",
        container="reemote-nginx",
        command=("nginx", "-v"),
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
