# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: inspect one Podman container from a real inventory.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Podman is already provisioned on the hosts: run the standalone
``provision_podman_runtime.py --inventory inventory.json --present True``
first. This example does not provision Podman itself and only imports utility
functions from that script.

``PodmanContainerInspect`` runs ``podman container inspect <container>`` and
returns the first JSON object with all Podman-reported configuration and state
preserved, or ``None`` when the command yields no object. The script is
self-contained: before gathering it creates a stopped container named
``reemote-inspect`` from ``docker.io/library/alpine:3.20`` with an elevated
``podman.container`` request, then gathers the fact rootful per family --
``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine -- for both the
existing container and a missing name so the ``None`` path is exercised too.
Its ``finally`` pass removes the example container and image again, so a run
leaves no residue behind. Results are printed in inventory order.

Run it with::

    uv run python examples/modules/podman/podman_podman_container_inspect.py --inventory inventory.json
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
    PodmanContainerInspect,
    PrivilegeError,
    format_log,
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
from provision_podman_runtime import (
    gather_podman_fact,
    inventory_parser,
    privilege_kwargs,
)

CONTAINER = "reemote-inspect"
MISSING_CONTAINER = "reemote-missing"
IMAGE = "docker.io/library/alpine:3.20"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the stopped demo container that the example inspects."""
    yield op(
        podman.container,
        name="Create the inspect demo container",
        container=CONTAINER,
        image=IMAGE,
        start=False,
        **privilege_kwargs(host.family),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo container and the image it pulled."""
    privilege = privilege_kwargs(host.family)
    yield op(
        podman.container,
        name="Remove the inspect demo container",
        container=CONTAINER,
        present=False,
        **privilege,
    )
    yield op(
        podman.image,
        name="Remove the inspect demo image",
        image=IMAGE,
        present=False,
        **privilege,
    )


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        existing: dict[str, object] = {}
        missing: dict[str, object] = {}
        ok = False
        try:
            _, report, _ = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            existing = await gather_podman_fact(
                inventory, PodmanContainerInspect, CONTAINER
            )
            missing = await gather_podman_fact(
                inventory, PodmanContainerInspect, MISSING_CONTAINER
            )
            ok = True
        finally:
            print("\n== Restore pass (remove the demo container and image) ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(
                    f"\nERROR: restore pass failed: {exc}", file=sys.stderr
                )
                if ok:
                    raise SystemExit(1) from exc

        for entry in inventory:
            name = entry["host"]
            if name not in existing:
                continue
            print(f"== {name}: podman.PodmanContainerInspect({CONTAINER!r}) ==")
            print(json.dumps(existing[name], indent=2))
            print(f"== {name}: podman.PodmanContainerInspect({MISSING_CONTAINER!r}) ==")
            print(json.dumps(missing[name], indent=2))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
