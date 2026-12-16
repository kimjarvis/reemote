# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: create and remove a Podman network with a fixed subnet and gateway.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Podman is already provisioned on the hosts: run the standalone
``provision_podman_runtime.py --inventory inventory.json --present True``
first. This example does not provision Podman itself and only imports utility
functions from that script.

The branch-free ``deploy`` reads ``PodmanNetworks``: it creates the named
bridge network with a fixed subnet, gateway and label, repeats the request
(no-op once it exists), then removes it with ``present=False`` and repeats the
removal to show the absent no-op. Existing networks are not reconfigured, and
Podman does not support Docker's ``scope``, ``ingress``, ``attachable`` or
``aux_addresses`` options -- the operation rejects them. Requests escalate with
the family's own tool -- ``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine,
which ships no ``sudo`` at all. Drop for rootless Podman owned by the
inventory user.

``main`` prints a dry-run plan followed by the real apply log (``--check`` stops
after the plan and makes no host changes). The script is self-restoring: its
``finally`` pass removes the network again after a real apply, never under
``--check``. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/podman/podman_network.py --inventory inventory.json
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

NETWORK = "reemote-demo"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise create, no-op repeat, remove and absent no-op."""
    privilege = privilege_kwargs(host.family)
    yield op(
        podman.network,
        name="Create demo network",
        network=NETWORK,
        driver="bridge",
        subnet="10.89.0.0/24",
        gateway="10.89.0.1",
        labels=("purpose=reemote-demo",),
        **privilege,
    )
    yield op(
        podman.network,
        name="Repeat create demo network (no-op)",
        network=NETWORK,
        driver="bridge",
        subnet="10.89.0.0/24",
        gateway="10.89.0.1",
        labels=("purpose=reemote-demo",),
        **privilege,
    )
    yield op(
        podman.network,
        name="Remove demo network",
        network=NETWORK,
        present=False,
        **privilege,
    )
    yield op(
        podman.network,
        name="Repeat remove demo network (no-op)",
        network=NETWORK,
        present=False,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo network if the example left it behind."""
    yield op(
        podman.network,
        name="Remove the demo network",
        network=NETWORK,
        present=False,
        **privilege_kwargs(host.family),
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
