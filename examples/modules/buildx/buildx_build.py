# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Build a container image with Podman from a self-provisioned context.

The Docker Buildx CLI this suite used to drive is absent on Enterprise Linux (the
AlmaLinux 10 demo host has no ``docker``/``buildx`` package), so the build now runs
through Podman instead. ``provision_podman`` installs Podman first.

The inventory is read from ``inventory.json`` in the current working directory and
validated, then filtered to the ``Ubuntu`` and ``RedHat`` families this suite
supports; with no host of either family the example prints a notice and exits 0.
The build context does not have to pre-exist: the deploy creates a world-writable
``/tmp/reemote-build`` directory, uploads a tiny ``Containerfile`` into it with the
unprivileged ``files`` operations, and only then runs ``podman.build``.

``podman.build`` reads ``PodmanImages`` and skips a tagged build when every
requested local tag already exists, so a second apply normally reports no change;
``force=True`` rebuilds regardless. Rootful Podman normally needs ``sudo=True``;
remove that flag for rootless Podman. The example prints a dry-run plan and then
applies one branch-free deploy; ``run`` closes the connections it opens.

Run it with::

    uv run python examples/modules/buildx/buildx_build.py
"""

import asyncio
import io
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
    files,
    format_log,
    format_plan,
    op,
    podman,
    run,
    validate_inventory,
)

# The podman provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_podman`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_podman import provision_podman

SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# A world-writable build context so the unprivileged files.put can populate it, and
# one module-level Containerfile stream: ``src`` is compared by identity across the
# two phases, so it is built once here rather than inside the generator.
CONTEXT_DIR = "/tmp/reemote-build"
CONTAINERFILE = io.BytesIO(
    b'FROM alpine:3.20\nRUN echo "built by reemote" >/out.txt\nCMD ["cat", "/out.txt"]\n'
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the context, upload the Containerfile, then build the tagged image.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The two ``files`` steps ride the connection as the login user (a
    ``/tmp`` path is writable there); ``podman.build`` is elevated for rootful
    Podman and idempotent on the ``localhost/reemote-demo:1.0`` tag it loads.
    """
    yield op(files.directory, name="Create build context", path=CONTEXT_DIR)
    yield op(
        files.put,
        name="Upload Containerfile",
        src=CONTAINERFILE,
        dest=f"{CONTEXT_DIR}/Containerfile",
    )
    yield op(
        podman.build,
        name="Build demo image",
        path=CONTEXT_DIR,
        tags=("localhost/reemote-demo:1.0",),
        build_args=(("VERSION", "1.0"),),
        pull=True,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        inventory = [e for e in inventory if e.get("family") in SUPPORTED_FAMILIES]
        if not inventory:
            print("== No Ubuntu/RedHat host in the inventory; nothing to do ==")
            return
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
