# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a pnpm project's package.json script with ``pnpm.run``.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``),
validates it up front with ``validate_inventory``, stages a disposable
user-owned project under ``/tmp`` with ``build`` and ``lint`` scripts, prints a
dry-run plan and applies the script runs over real SSH. ``--check`` stops after
the read-only plan (and reports an absent disposable project instead of
creating it).

``pnpm.run`` is deliberately non-idempotent: it always yields
``sh -c 'cd <directory> && pnpm run <script> <args>'``. Because the directory
change and pnpm run inside one shell wrapper, elevation (when used on a
root-owned project) covers both. ``--if-present`` precedes the script name so
pnpm consumes it; everything after the name is forwarded to the script. Use a
``when`` predicate backed by the source-delivery operation when a build should
run only after application code changes.

The deploy exercises the operation's option shapes: a sequence of arguments
with ``if_present=True``, a single string of arguments with
``if_present=False``, and a missing script with ``if_present=True`` that pnpm
skips quietly rather than failing. A cleanup deploy removes the disposable
project tree in a ``finally``.

This example assumes pnpm is already provisioned on every host: run the
standalone ``provision_pnpm.py --inventory inventory.json --present True``
first. It does not provision pnpm itself; the deploy runs unguarded on all
three supported families because the project lives in the connecting user's
``/tmp`` and needs no sudo or doas.

Run it with::

    uv run python examples/modules/pnpm/pnpm_run.py --inventory inventory.json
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
    pnpm,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_pnpm`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pnpm import inventory_parser

# The disposable project this example stages and removes again.
PROJECT_DIRECTORY = "/tmp/reemote-pnpm-example-run"
PROJECT_MANIFEST = f"{PROJECT_DIRECTORY}/package.json"
PROJECT_PACKAGE_JSON = (
    "{\n"
    '  "name": "reemote-pnpm-run-demo",\n'
    '  "version": "1.0.0",\n'
    '  "private": true,\n'
    '  "scripts": {\n'
    '    "build": "echo reemote-pnpm-demo-build",\n'
    '    "lint": "echo reemote-pnpm-demo-lint"\n'
    "  }\n"
    "}\n"
)

SCRIPT = "build"


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the disposable project directory and stage its manifest."""
    yield op(
        files.directory,
        name="Create the example project directory",
        path=PROJECT_DIRECTORY,
        mode="0755",
    )
    yield op(
        files.install,
        name="Stage the example project manifest",
        content=PROJECT_PACKAGE_JSON,
        dest=PROJECT_MANIFEST,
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
    """Run scripts exercising tuple/string args and both if_present values."""
    yield op(
        pnpm.run,
        name="Run package script with argument tuple",
        script=SCRIPT,
        directory=PROJECT_DIRECTORY,
        args=("--mode", "production"),
        if_present=True,
    )
    yield op(
        pnpm.run,
        name="Run package script with string arguments",
        script="lint",
        directory=PROJECT_DIRECTORY,
        args="--fix",
        if_present=False,
    )
    yield op(
        pnpm.run,
        name="Skip an absent script with if_present",
        script="missing-script",
        directory=PROJECT_DIRECTORY,
        if_present=True,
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
                    + "; skipping the run plan (run without --check to stage it)."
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

            plans, report, _hosts = await run(inventory, deploy)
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
