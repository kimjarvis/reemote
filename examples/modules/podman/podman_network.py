# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create a Podman network with a fixed subnet and gateway.

The inventory is read from ``inventory.json`` in the current working directory
and validated. ``podman.network`` reads
``PodmanNetworks`` and creates the named network only when it is absent. Existing
networks are not reconfigured; set ``present=False`` to remove one instead.
Podman does not support Docker's ``scope``, ``ingress``, ``attachable`` or
``aux_addresses`` options, and the operation rejects them.

The example prints a dry-run plan and then applies the same branch-free deploy.
Rootful Podman needs elevation, spelled per family: ``sudo`` on the
Ubuntu and RedHat hosts and ``doas`` on the Alpine ones, which ship no
``sudo``. Drop both flags for rootless Podman owned by the inventory
user. ``run`` closes its SSH connections.

The demo hosts may ship no Podman at all, so the script first awaits
``provision_podman`` from the sibling ``provision_podman_runtime.py`` --
which installs the package for each host's family and seeds the demo build
and compose contexts where absent -- before running its own example.

Run it with::

    uv run python examples/modules/podman/podman_network.py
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
# sys.path so ``import provision_podman_runtime`` resolves whether the example
# is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_podman_runtime import provision_podman


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the demo bridge network exists."""
    yield op(
        podman.network,
        name="Create demo network",
        network="reemote-demo",
        subnet="10.89.0.0/24",
        gateway="10.89.0.1",
        labels=("purpose=reemote-demo",),
        sudo=host.family != "Alpine",
        doas=host.family == "Alpine",
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install podman and seed the demo contexts on every host first, so
        # the example runs against a real binary instead of exiting 127 (see
        # provision_podman_runtime.py).
        print("\n== Provisioning podman (provision_podman_runtime.py) ==")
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
