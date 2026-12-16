# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Apply Ruff's safe and unsafe automatic lint fixes to staged demo modules.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, stages a
disposable user-owned project under ``/tmp``, and runs a two-phase deploy;
``--check`` stops after the read-only dry plan (probing the setup with a dry
bootstrap and never creating or removing it). ``ruff.fix`` gathers JSON
diagnostics first and emits ``ruff check --fix`` only when an applicable fix
exists. The deploy exercises every operation argument: ``paths``, ``select``
and ``ignore`` over a safe ``F401``/``I001`` module resolved through ``cwd``
(removing only the unused import because ``I001`` is ignored, then repeating to
show convergence); a configured ``F841`` unused-variable finding with
``unsafe_fixes=False`` (no applicable fix); and the same finding with
``unsafe_fixes=True`` (the unsafe fix is applied), repeated to show convergence.
A cleanup deploy in ``finally`` removes the staged project tree.

This example assumes Ruff is already provisioned on every host: run the
standalone ``provision_ruff.py --inventory inventory.json --present True``
first. It does not provision Ruff itself and covers all three supported
families. The disposable project is removed again in a ``finally`` cleanup
deploy, leaving the shared host as found.

Run it with::

    uv run python examples/modules/ruff/ruff_fix.py --inventory inventory.json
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
    OperationError,
    OperationRequest,
    PrivilegeError,
    files,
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

# The disposable project this example stages and removes again. Under the
# connecting user's /tmp so the whole cycle is unprivileged on every family.
PROJECT_DIRECTORY = "/tmp/reemote-ruff-example-fix"
SAFE_PATH = f"{PROJECT_DIRECTORY}/safe.py"
UNSAFE_PATH = f"{PROJECT_DIRECTORY}/unsafe.py"
CONFIG_PATH = f"{PROJECT_DIRECTORY}/fix.toml"

# Carries a safe F401 unused import and a safe I001 unsorted import block.
SAFE_SOURCE = '''\
"""A demo module carrying safe, fixable findings."""

import os
import sys
import json


def combine(values):
    return json.dumps(values)


def names(folder):
    return os.listdir(folder)
'''

# Carries F841 unused variable, whose automatic fix Ruff marks unsafe.
UNSAFE_SOURCE = '''\
"""A demo module carrying an unsafe fixable finding."""


def unused():
    value = 1
    return 2
'''

# Enables F841 so the configured unsafe-fix branch has a finding to gate on.
CONFIG_SOURCE = '''\
[lint]
select = ["F841"]
'''


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the disposable project and stage its sources and config file."""
    yield op(
        files.directory,
        name="Create the example project directory",
        path=PROJECT_DIRECTORY,
        mode="0755",
    )
    yield op(
        files.install,
        name="Stage the safe-fix demo module",
        content=SAFE_SOURCE,
        dest=SAFE_PATH,
        mode="0644",
    )
    yield op(
        files.install,
        name="Stage the unsafe-fix demo module",
        content=UNSAFE_SOURCE,
        dest=UNSAFE_PATH,
        mode="0644",
    )
    yield op(
        files.install,
        name="Stage the example Ruff configuration",
        content=CONFIG_SOURCE,
        dest=CONFIG_PATH,
        mode="0644",
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the disposable project tree (``rm -rf``, idempotent)."""
    yield op(
        files.directory,
        name="Remove the example project directory",
        path=PROJECT_DIRECTORY,
        present=False,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Apply safe fixes, gate unsafe fixes, then apply them, repeating each."""
    yield op(
        ruff.fix,
        name="Apply safe Ruff fixes",
        paths=("safe.py",),
        select=("F401", "I001"),
        ignore=("I001",),
        cwd=PROJECT_DIRECTORY,
    )
    yield op(
        ruff.fix,
        name="Re-run safe Ruff fixes (no-op)",
        paths=("safe.py",),
        select=("F401", "I001"),
        ignore=("I001",),
        cwd=PROJECT_DIRECTORY,
    )
    yield op(
        ruff.fix,
        name="Skip unsafe fixes by default (no-op)",
        paths=("unsafe.py",),
        config=CONFIG_PATH,
        unsafe_fixes=False,
        cwd=PROJECT_DIRECTORY,
    )
    yield op(
        ruff.fix,
        name="Apply unsafe Ruff fix",
        paths=("unsafe.py",),
        config=CONFIG_PATH,
        unsafe_fixes=True,
        cwd=PROJECT_DIRECTORY,
    )
    yield op(
        ruff.fix,
        name="Re-run unsafe Ruff fix (no-op)",
        paths=("unsafe.py",),
        config=CONFIG_PATH,
        unsafe_fixes=True,
        cwd=PROJECT_DIRECTORY,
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
            # Read-only preview: probe the disposable project with a dry
            # bootstrap and never create or remove it in check mode.
            print("\n== Check (read-only): probing the example setup ==")
            bootstrap_plans, _, _hosts = await run(inventory, bootstrap, dry=True)
            print("\n== Bootstrap plan (prepare phase, --dry) ==")
            print(format_plan(bootstrap_plans))
            missing = [
                host_name
                for host_name, host_plans in bootstrap_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nExample project is absent on "
                    + ", ".join(missing)
                    + "; skipping the fix plan (run without --check to stage it)."
                )
                return
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        print("\n== Staging the example project ==")
        await run(inventory, bootstrap)
        ok = False
        try:
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            _, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the example project ==")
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
    except (CommandError, HostConnectionError, OperationError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
