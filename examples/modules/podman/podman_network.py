# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create a Podman network with a fixed subnet and gateway.

The module-level inventory targets two real SSH hosts. ``podman.network`` reads
``PodmanNetworks`` and creates the named network only when it is absent. Existing
networks are not reconfigured; set ``present=False`` to remove one instead.
Podman does not support Docker's ``scope``, ``ingress``, ``attachable`` or
``aux_addresses`` options, and the operation rejects them.

The example prints a dry-run plan and then applies the same branch-free deploy.
Rootful Podman normally needs ``sudo=True``; remove that flag for rootless
Podman. ``run`` closes its SSH connections.

Run it with::

    uv run python examples/modules/podman/podman_network.py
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
    """Ensure the demo bridge network exists."""
    yield op(
        podman.network,
        name="Create demo network",
        network="reemote-demo",
        subnet="10.89.0.0/24",
        gateway="10.89.0.1",
        labels=("purpose=reemote-demo",),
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
