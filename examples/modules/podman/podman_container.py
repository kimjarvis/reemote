# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy a Podman container and show fact-backed idempotence.

The module-level inventory targets two real SSH hosts. ``deploy`` yields one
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
    podman,
    run,
    validate_inventory,
)

INVENTORY = [
    {
        "host": "web1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.101",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
    {
        "host": "web2",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.102",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]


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
        print(f"Podman deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
