# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pull a versioned Podman image and show tag-based idempotence.

The inventory is read from ``inventory.json`` in the current working directory
and validated. ``podman.image`` reads
``PodmanImages`` and pulls a non-latest tag only when it is absent, so the second
deployment normally reports no change. Use ``image="nginx:latest"`` to refresh
on every run, or ``force=True`` to force any image to be pulled again.

The example prints a dry-run plan and then applies the same branch-free deploy.
Rootful Podman needs elevation, spelled per family: ``sudo`` on the
Ubuntu and RedHat hosts and ``doas`` on the Alpine ones, which ship no
``sudo``. Drop both flags for rootless Podman owned by the inventory
user. ``run`` closes its connections.

The demo hosts may ship no Podman at all, so the script first awaits
``provision_podman`` from the sibling ``provision_podman_runtime.py`` --
which installs the package for each host's family and seeds the demo build
and compose contexts where absent -- before running its own example.

Run it with::

    uv run python examples/modules/podman/podman_image.py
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
    """Ensure the versioned nginx image is present."""
    yield op(
        podman.image,
        name="Pull nginx 1.27 image",
        image="docker.io/library/nginx:1.27-alpine",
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
