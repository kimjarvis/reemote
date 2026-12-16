# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a pnpm project's declared dependencies with ``pnpm.install``.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``),
validates it up front with ``validate_inventory``, stages a disposable
user-owned project under ``/tmp``, prints a dry-run plan and applies the install
over real SSH. ``--check`` stops after the read-only plan (and, when the
disposable project is absent, reports that instead of creating it).

``pnpm.install`` reads ``PnpmModulesUpToDate``, which compares the project's
lockfile with ``node_modules/.pnpm/lock.yaml``. When they match, the operation
reports no change. Otherwise it yields
``sh -c 'cd <directory> && pnpm install'`` with the requested lockfile,
lifecycle-script and package-import options. Because the directory change and
pnpm run inside one shell wrapper, elevation (when used on a root-owned project)
covers both. A ``package.json`` edit not yet reflected in ``pnpm-lock.yaml`` is
intentionally missed; deploy both files together.

The example yields the same install request twice to show apply-phase
idempotence: both are planned from the pre-deployment state, but the second
apply step sees the first install's updated lockfile and reports no change. The
manifest pins a tiny dependency and the install uses ``frozen_lockfile=False``,
``ignore_scripts=True`` and ``package_import_method="hardlink"``. A cleanup
deploy removes the disposable project tree in a ``finally``, so the shared host
is left as found.

This example assumes pnpm is already provisioned on every host: run the
standalone ``provision_pnpm.py --inventory inventory.json --present True``
first. It does not provision pnpm itself; the deploy runs unguarded on all
three supported families because the project lives in the connecting user's
``/tmp`` and needs no sudo or doas.

Run it with::

    uv run python examples/modules/pnpm/pnpm_install.py --inventory inventory.json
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

# The disposable project this example stages and removes again. Under the
# connecting user's /tmp so the whole cycle is unprivileged on every family.
PROJECT_DIRECTORY = "/tmp/reemote-pnpm-example-install"
PROJECT_MANIFEST = f"{PROJECT_DIRECTORY}/package.json"
PROJECT_PACKAGE_JSON = (
    "{\n"
    '  "name": "reemote-pnpm-install-demo",\n'
    '  "version": "1.0.0",\n'
    '  "private": true,\n'
    '  "dependencies": {\n'
    '    "is-number": "7.0.0"\n'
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
    """Install twice so the apply log shows the second request converging."""
    yield op(
        pnpm.install,
        name="Install project dependencies",
        directory=PROJECT_DIRECTORY,
        frozen_lockfile=False,
        ignore_scripts=True,
        package_import_method="hardlink",
    )
    yield op(
        pnpm.install,
        name="Repeat install (no-op)",
        directory=PROJECT_DIRECTORY,
        frozen_lockfile=False,
        ignore_scripts=True,
        package_import_method="hardlink",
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
                    + "; skipping the install plan (run without --check to stage it)."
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
