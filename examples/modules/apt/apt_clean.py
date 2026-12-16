# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove every cached apt package file over a real SSH transport.

``apt.clean`` is the equivalent of Ansible's standalone ``clean: yes`` step:
it runs ``apt-get clean``, removing retrieved package files from apt's archives
without uninstalling anything. The operation is stateless, like ``apt.update``
and ``dnf.clean``: it always reports a change when requested, even when the
cache is already empty. Callers that need change-gated cleanup should gate the
request themselves.

Later package operations may download the package files again. The example reads
the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
assumes the module's supporting software is already provisioned with
``provision_apt.py --inventory inventory.json --present True``; it does not
provision it itself. ``--check`` (``-c``) stops after the dry plan without
touching any host. Removing the cached packages is irreversible -- apt
re-downloads them if a later operation needs them -- but no packages are
uninstalled and the example creates no files of its own to clean up. The Ubuntu
``when`` guard skips hosts where apt is unavailable without materializing the
request.

Run it with::

    uv run python examples/modules/apt/apt_clean.py --inventory inventory.json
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
    apt,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The apt provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apt`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apt import inventory_parser


def is_ubuntu(host: Host) -> bool:
    """Skip non-Ubuntu hosts using only static inventory data."""
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Clear apt's package cache; the command needs root."""
    yield op(
        apt.clean,
        name="Clear apt package cache",
        sudo=True,
        when=is_ubuntu,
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

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
