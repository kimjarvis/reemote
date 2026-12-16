# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: deploy a Podman container lifecycle and show fact-backed idempotence.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Podman is already provisioned on the hosts: run the standalone
``provision_podman_runtime.py --inventory inventory.json --present True``
first. This example does not provision Podman itself and only imports utility
functions from that script.

The branch-free ``deploy`` exercises the container lifecycle against
``PodmanPs``: it creates and starts a named nginx container with a port mapping,
labels, environment variables, a hostname and a restart policy, repeats the
request to show convergence, stops it and repeats the stop, starts it again,
forces a recreate, then removes it and repeats the removal to show the absent
no-op. Requests escalate with the family's own tool -- ``sudo`` on Ubuntu and
RedHat, ``doas`` on Alpine, which ships no ``sudo`` at all. Drop that for
rootless Podman owned by the inventory user.

``main`` prints a dry-run plan followed by the real apply log (``--check`` stops
after the plan and makes no host changes). The script is self-restoring: its
``finally`` pass removes the container and the pulled image after a real apply,
never under ``--check``. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/podman/podman_container.py --inventory inventory.json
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
from provision_podman_runtime import inventory_parser, privilege_kwargs

CONTAINER = "reemote-nginx"
IMAGE = "docker.io/library/nginx:alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise create, no-op, stop, start, force recreate and remove."""
    privilege = privilege_kwargs(host.family)
    yield op(
        podman.container,
        name="Deploy nginx container",
        container=CONTAINER,
        image=IMAGE,
        ports=("8080:80",),
        labels=("purpose=reemote-demo",),
        env_vars=("REEMOTE_DEMO=1",),
        restart_policy="unless-stopped",
        hostname=CONTAINER,
        start=True,
        **privilege,
    )
    yield op(
        podman.container,
        name="Repeat deploy nginx container (no-op)",
        container=CONTAINER,
        image=IMAGE,
        ports=("8080:80",),
        labels=("purpose=reemote-demo",),
        env_vars=("REEMOTE_DEMO=1",),
        restart_policy="unless-stopped",
        hostname=CONTAINER,
        start=True,
        **privilege,
    )
    yield op(
        podman.container,
        name="Stop nginx container",
        container=CONTAINER,
        image=IMAGE,
        start=False,
        **privilege,
    )
    yield op(
        podman.container,
        name="Repeat stop nginx container (no-op)",
        container=CONTAINER,
        image=IMAGE,
        start=False,
        **privilege,
    )
    yield op(
        podman.container,
        name="Start nginx container again",
        container=CONTAINER,
        image=IMAGE,
        start=True,
        **privilege,
    )
    yield op(
        podman.container,
        name="Force recreate nginx container",
        container=CONTAINER,
        image=IMAGE,
        ports=("8080:80",),
        labels=("purpose=reemote-demo",),
        env_vars=("REEMOTE_DEMO=1",),
        restart_policy="unless-stopped",
        hostname=CONTAINER,
        start=True,
        force=True,
        **privilege,
    )
    yield op(
        podman.container,
        name="Remove nginx container",
        container=CONTAINER,
        present=False,
        **privilege,
    )
    yield op(
        podman.container,
        name="Repeat remove nginx container (no-op)",
        container=CONTAINER,
        present=False,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo container and image if the example left them behind."""
    privilege = privilege_kwargs(host.family)
    yield op(
        podman.container,
        name="Remove the demo container",
        container=CONTAINER,
        present=False,
        **privilege,
    )
    yield op(
        podman.image,
        name="Remove the demo image",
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
