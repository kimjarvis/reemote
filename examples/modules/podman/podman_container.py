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
same deploy and prints the log. Rootful Podman needs elevation, spelled per family: ``sudo`` on the
Ubuntu and RedHat hosts and ``doas`` on the Alpine ones, which ship no
``sudo``. Drop both flags for rootless Podman owned by the inventory user.
``run`` closes the connections it opens.

The demo hosts may ship no Podman at all, so the script first awaits
``provision_podman`` from the sibling ``provision_podman_runtime.py`` --
which installs the package for each host's family and seeds the demo build
and compose contexts where absent -- before running its own example.

Run it with::

    uv run python examples/modules/podman/podman_container.py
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
    """Ensure the demo container exists and is running."""
    yield op(
        podman.container,
        name="Deploy nginx container",
        container="reemote-nginx",
        image="docker.io/library/nginx:alpine",
        ports=("8080:80",),
        restart_policy="unless-stopped",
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
