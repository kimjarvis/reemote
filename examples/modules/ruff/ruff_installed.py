# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, pin, placement-check, remove, and restore Ruff with ``ruff.installed``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and runs
the same deploy through reemote's dry-run and apply phases. The deploy installs
Ruff 0.17.2 with ``uv tool install --force``, repeats the request to demonstrate
idempotence, asserts a deliberately wrong ``bin_dir`` to exercise the placement
check (which forces a reinstall), removes the tool, repeats the removal, and
restores the provisioned Ruff. Requests stay unprivileged because ``uv tool``
manages the connecting user's tool directory. ``--check`` stops after the
read-only dry plan and makes no host changes.

This example assumes Ruff is already provisioned on every host: run the
standalone ``provision_ruff.py --inventory inventory.json --present True``
first. It does not provision Ruff itself and covers all three supported
families. A cleanup deploy in ``finally`` restores the pinned Ruff if the main
cycle stopped before its own restore, so the shared host is left as found.

Run it with::

    uv run python examples/modules/ruff/ruff_installed.py --inventory inventory.json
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
    ruff,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_ruff`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_ruff import inventory_parser

VERSION = "0.17.2"

# A deliberately non-existent tool bin: ``bin_dir`` is a placement assertion
# (not an install destination), so naming a directory that does not own the
# resolved executable forces one reinstall and exercises that branch.
WRONG_BIN_DIR = "/opt/reemote-not-the-ruff-bin"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install, placement-check, remove, and restore pinned Ruff."""
    yield op(
        ruff.installed,
        name="Install pinned Ruff",
        version=VERSION,
        installer="uv",
    )
    yield op(
        ruff.installed,
        name="Re-run install (no-op)",
        version=VERSION,
        installer="uv",
    )
    yield op(
        ruff.installed,
        name="Re-assert placement with a wrong bin_dir (reinstall)",
        version=VERSION,
        installer="uv",
        bin_dir=WRONG_BIN_DIR,
    )
    yield op(
        ruff.installed,
        name="Remove Ruff",
        present=False,
        installer="uv",
    )
    yield op(
        ruff.installed,
        name="Re-run removal (no-op)",
        present=False,
        installer="uv",
    )
    yield op(
        ruff.installed,
        name="Restore pinned Ruff",
        version=VERSION,
        installer="uv",
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Restore the provisioned pinned Ruff after an interrupted cycle."""
    yield op(
        ruff.installed,
        name="Restore provisioned Ruff",
        version=VERSION,
        installer="uv",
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

        if args.check:
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        ok = False
        try:
            _, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Restoring the provisioned Ruff ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
