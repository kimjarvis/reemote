# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: run commands inside a running Podman container.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Podman is already provisioned on the hosts: run the standalone
``provision_podman_runtime.py --inventory inventory.json --present True``
first. This example does not provision Podman itself and only imports utility
functions from that script.

The script is self-contained: ``deploy`` first creates and starts a container
named ``reemote-exec`` from ``docker.io/library/alpine:3.20`` running
``sleep 300``, then exercises ``podman.container_exec``, which is stateless and
always executes its command: an explicit argv tuple, a shell command string
that runs through ``sh -c`` with environment variables, a working directory and
a user, and a detached argv command. Requests escalate with the family's own
tool -- ``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine, which ships no
``sudo`` at all. Drop for rootless Podman owned by the inventory user.

``main`` prints a dry-run plan followed by the real apply log (``--check`` stops
after the plan and makes no host changes). The script is self-restoring: its
``finally`` pass removes the demo container and the image it pulled after a real
apply, never under ``--check``. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/podman/podman_container_exec.py --inventory inventory.json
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

CONTAINER = "reemote-exec"
IMAGE = "docker.io/library/alpine:3.20"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the running demo container and exercise exec variants."""
    privilege = privilege_kwargs(host.family)
    yield op(
        podman.container,
        name="Create running exec demo container",
        container=CONTAINER,
        image=IMAGE,
        command="sleep 300",
        start=True,
        **privilege,
    )
    yield op(
        podman.container_exec,
        name="Exec explicit argv in container",
        container=CONTAINER,
        command=("echo", "hello from argv"),
        **privilege,
    )
    yield op(
        podman.container_exec,
        name="Exec shell command with env, workdir and user",
        container=CONTAINER,
        command='echo "$REEMOTE_DEMO" && pwd && id -un',
        user="root",
        workdir="/tmp",
        env=(("REEMOTE_DEMO", "exec-demo"),),
        **privilege,
    )
    yield op(
        podman.container_exec,
        name="Exec detached command in container",
        container=CONTAINER,
        command=("true",),
        detach=True,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo container and the image it pulled."""
    privilege = privilege_kwargs(host.family)
    yield op(
        podman.container,
        name="Remove the exec demo container",
        container=CONTAINER,
        present=False,
        **privilege,
    )
    yield op(
        podman.image,
        name="Remove the exec demo image",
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
