# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: deploy and remove a Podman Compose project from target-side files.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Podman is already provisioned on the hosts: run the standalone
``provision_podman_runtime.py --inventory inventory.json --present True``
first, which also seeds the demo Compose project under ``/srv/reemote-compose``.
This example does not provision Podman itself and only imports utility
functions from that script.

``podman.compose`` is stateless and always invokes Compose; the CLI decides
whether any service needs changing. The branch-free ``deploy`` runs
``podman compose up -d`` for the demo project with ``pull="missing"``, repeats
the request, then runs ``down`` with ``remove_volumes=True`` and repeats the
removal. Requests escalate with the family's own tool -- ``sudo`` on Ubuntu and
RedHat, ``doas`` on Alpine, which ships no ``sudo`` at all. Drop for rootless
Podman owned by the inventory user.

``main`` prints a dry-run plan followed by the real apply log (``--check`` stops
after the plan and makes no host changes). The script is self-restoring: its
``finally`` pass brings the project down (removing volumes) and removes the
image Compose pulled after a real apply, never under ``--check``. ``run``
closes every connection it opens.

Run it with::

    uv run python examples/modules/podman/podman_compose.py --inventory inventory.json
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
    files,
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
from provision_podman_runtime import (
    COMPOSE_FILE,
    inventory_parser,
    privilege_kwargs,
)

PROJECT_DIRECTORY = "/srv/reemote-compose"
PROJECT_NAME = "reemote-demo"
IMAGE = "docker.io/library/alpine:3.20"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise compose up, a repeat up, down and a repeat down."""
    privilege = privilege_kwargs(host.family)
    yield op(
        files.install,
        name="Ensure demo Compose project file",
        content=COMPOSE_FILE,
        dest=f"{PROJECT_DIRECTORY}/compose.yaml",
        mode="0644",
        **privilege,
    )
    yield op(
        podman.compose,
        name="Deploy demo Compose project",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        pull="missing",
        **privilege,
    )
    yield op(
        podman.compose,
        name="Repeat deploy demo Compose project",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        pull="missing",
        **privilege,
    )
    yield op(
        podman.compose,
        name="Remove demo Compose project with volumes",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        present=False,
        remove_volumes=True,
        **privilege,
    )
    yield op(
        podman.compose,
        name="Repeat remove demo Compose project",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        present=False,
        remove_volumes=True,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Bring the project down and remove the image it pulled."""
    privilege = privilege_kwargs(host.family)
    yield op(
        podman.compose,
        name="Bring the demo Compose project down",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        present=False,
        remove_volumes=True,
        **privilege,
    )
    yield op(
        podman.image,
        name="Remove the Compose demo image",
        image=IMAGE,
        present=False,
        **privilege,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return
        ok = False
        try:
            _, report, _ = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Restore pass (undo the example) ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
