# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, update and remove pnpm packages with ``pnpm.packages``.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``),
validates it up front with ``validate_inventory``, stages a disposable
user-owned project under ``/tmp``, prints a dry-run plan and applies a
self-restoring global and project-scoped package cycle over real SSH.
``--check`` stops after the read-only plan (and, when the disposable project is
absent, reports that instead of creating it).

``pnpm.packages`` reads ``PnpmPackages`` and installs only missing names or
versions that do not satisfy an exact pin. Reemote's ``<pkg>=<version>`` spelling
is translated to pnpm's native ``<pkg>@<version>`` token. ``latest=True`` updates
installed, unpinned packages on every run because the fact has no registry
version to compare. Removal is version-aware but sends bare package names.

In the global scope the example installs a pinned package and an unpinned one,
repeats the install to demonstrate apply-phase idempotence (prepare plans from
the initial state, while apply recreates its fact cache per lockstep step),
updates the unpinned package with ``latest=True``, then removes both and repeats
the removal. In the project scope it stages
``/tmp/reemote-pnpm-example-packages`` and installs a pinned development
dependency with ``directory=...`` and ``dev=True``, repeats the install, then
removes it and repeats the removal -- exercising the directory-scoped
``PnpmPackages`` fact, the ``--save-dev`` install command and the project
remove command.

No request is elevated: pnpm itself refuses an elevated global write
(``ERR_PNPM_SUDO_NOT_SUPPORTED``) because its global tree lives in the invoking
user's home directory, and the project is owned by the connecting user under
``/tmp``. Every request does carry an ``env`` ``PATH``, read from the host by
``pnpm_global_path`` before the deploy: pnpm rechecks, on each ``--global add``,
that the directory it links executables into is on ``PATH``, and on the Ubuntu
and Alpine demo hosts the provisioner's ``~/.local/bin`` is exported only by a
login shell the transport never starts. The value is resolved control-side, so
the deploy itself stays branch-free and the plan and apply sequences match.

A cleanup deploy removes the disposable project tree in a ``finally``, so the
shared host is left as found (the global packages were removed by the cycle
itself). This example assumes pnpm is already provisioned on every host: run the
standalone ``provision_pnpm.py --inventory inventory.json --present True``
first. It does not provision pnpm itself and covers all three supported
families.

Run it with::

    uv run python examples/modules/pnpm/pnpm_packages_op.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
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
from provision_pnpm import inventory_parser, pnpm_global_path

# Global packages: one exact pin (translated to pnpm's ``is-number@6.0.0``) and
# one unpinned package that the ``latest=True`` request can update.
GLOBAL_PACKAGES = ("is-number=6.0.0", "ms")
LATEST_PACKAGES = ("ms",)

# The disposable project this example stages and removes again. Under the
# connecting user's /tmp so the whole cycle is unprivileged on every family.
PROJECT_DIRECTORY = "/tmp/reemote-pnpm-example-packages"
PROJECT_MANIFEST = f"{PROJECT_DIRECTORY}/package.json"
PROJECT_PACKAGE_JSON = (
    "{\n"
    '  "name": "reemote-pnpm-packages-demo",\n'
    '  "version": "1.0.0",\n'
    '  "private": true\n'
    "}\n"
)
PROJECT_PACKAGES = ("left-pad=1.3.0",)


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


def make_deploy(
    paths: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Bind the per-host ``PATH`` read to a deploy of the write cycle below.

    ``env`` is a request meta-parameter rather than an operation argument, so
    the requests differ only in the text of the ``PATH`` the remote ``env``
    prefix carries. Building the deploy from a map resolved before it runs keeps
    the generator branch-free: every host yields the same requests in the same
    order, which is what the prepare/apply determinism rule asks for.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        """Exercise the global and project-scoped package branches in turn."""
        env = {"PATH": paths[host.name]} if host.name in paths else None
        yield op(
            pnpm.packages,
            name="Install global pnpm packages",
            packages=GLOBAL_PACKAGES,
            env=env,
        )
        yield op(
            pnpm.packages,
            name="Repeat global install (no-op)",
            packages=GLOBAL_PACKAGES,
            env=env,
        )
        yield op(
            pnpm.packages,
            name="Update unpinned global package",
            packages=LATEST_PACKAGES,
            latest=True,
            env=env,
        )
        yield op(
            pnpm.packages,
            name="Remove global pnpm packages",
            packages=GLOBAL_PACKAGES,
            present=False,
            env=env,
        )
        yield op(
            pnpm.packages,
            name="Repeat global removal (no-op)",
            packages=GLOBAL_PACKAGES,
            present=False,
            env=env,
        )
        yield op(
            pnpm.packages,
            name="Install project dev dependency",
            packages=PROJECT_PACKAGES,
            directory=PROJECT_DIRECTORY,
            dev=True,
            env=env,
        )
        yield op(
            pnpm.packages,
            name="Repeat project dev install (no-op)",
            packages=PROJECT_PACKAGES,
            directory=PROJECT_DIRECTORY,
            dev=True,
            env=env,
        )
        yield op(
            pnpm.packages,
            name="Remove project dev dependency",
            packages=PROJECT_PACKAGES,
            directory=PROJECT_DIRECTORY,
            present=False,
            env=env,
        )
        yield op(
            pnpm.packages,
            name="Repeat project dev removal (no-op)",
            packages=PROJECT_PACKAGES,
            directory=PROJECT_DIRECTORY,
            present=False,
            env=env,
        )

    return deploy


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
        paths = await pnpm_global_path(inventory)
        print("\n== PATH carried by the global writes ==")
        for entry in inventory:
            print(f"{entry['host']}: {paths.get(entry['host'], '<session PATH>')}")
        deploy = make_deploy(paths)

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
                    + "; skipping the packages plan (run without --check to stage it)."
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
