# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Update every outdated direct dependency in a pnpm project.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``),
validates it up front with ``validate_inventory``, stages a disposable
user-owned project under ``/tmp`` whose manifest pins an outdated dependency,
prints a dry-run plan and applies the update over real SSH. ``--check`` stops
after the read-only plan (and reports an absent disposable project instead of
creating it).

``pnpm.update`` reads ``PnpmOutdated`` and runs
``sh -c 'cd <directory> && pnpm update --latest'`` only when at least one
package's ``current`` version differs from ``latest``. Deprecation-only rows do
not trigger a command because an update cannot clear a package's deprecated
status. The update can cross major versions and rewrites both the manifest's
version ranges and the lockfile, so review the resulting changes before using
it on a production project.

The example repeats the operation to show apply-phase idempotence: both requests
are planned from the pre-deployment state, but the second apply step sees the
first update's fresh fact state and reports no change. The disposable project
and its updated files are removed by a cleanup deploy in a ``finally``.

This example assumes pnpm is already provisioned on every host: run the
standalone ``provision_pnpm.py --inventory inventory.json --present True``
first. It does not provision pnpm itself; the deploy runs unguarded on all
three supported families because the project lives in the connecting user's
``/tmp`` and needs no sudo or doas.

Run it with::

    uv run python examples/modules/pnpm/pnpm_update.py --inventory inventory.json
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

# The disposable project this example stages and removes again. The pinned
# ancient dependency gives the update a real pending change to converge on.
PROJECT_DIRECTORY = "/tmp/reemote-pnpm-example-update"
PROJECT_MANIFEST = f"{PROJECT_DIRECTORY}/package.json"
PROJECT_PACKAGE_JSON = (
    "{\n"
    '  "name": "reemote-pnpm-update-demo",\n'
    '  "version": "1.0.0",\n'
    '  "private": true,\n'
    '  "dependencies": {\n'
    '    "is-number": "6.0.0"\n'
    "  }\n"
    "}\n"
)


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
    """Update twice so the apply log shows the second request converging."""
    yield op(
        pnpm.update,
        name="Update project dependencies",
        directory=PROJECT_DIRECTORY,
    )
    yield op(
        pnpm.update,
        name="Repeat update (no-op)",
        directory=PROJECT_DIRECTORY,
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
                    + "; skipping the update plan (run without --check to stage it)."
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
