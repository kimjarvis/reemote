# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``pnpm.PnpmModulesUpToDate`` for two projects on the demo hosts.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``),
validates it up front with ``validate_inventory``, stages two disposable
user-owned projects under ``/tmp``, prints both answers as JSON, and removes
the projects again in a ``finally`` cleanup deploy.

The fact compares ``pnpm-lock.yaml`` with the copy pnpm installed at
``node_modules/.pnpm/lock.yaml``. A true answer means the installed packages came
from the current lockfile; it does not prove package.json agrees with it. The
first staged project has byte-identical current and installed copies, so every
host reports ``true``; the second has a differing installed copy, so every host
reports ``false``. This fact needs only POSIX ``cmp``, not a pnpm executable,
but the example follows the directory's provisioned-client convention.

This example assumes pnpm is already provisioned on every host: run the
standalone ``provision_pnpm.py --inventory inventory.json --present True``
first. It does not provision pnpm itself and covers all three supported
families.

Run it with::

    uv run python examples/modules/pnpm/pnpm_modules_up_to_date.py --inventory inventory.json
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
    PnpmModulesUpToDate,
    PrivilegeError,
    files,
    gather_fact,
    op,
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

# The two disposable projects this example stages and removes again. Under the
# connecting user's /tmp so the whole cycle is unprivileged on every family.
PROJECT_DIRECTORY = "/tmp/reemote-pnpm-example-modules-up-to-date"
SYNCED_DIRECTORY = f"{PROJECT_DIRECTORY}/synced"
STALE_DIRECTORY = f"{PROJECT_DIRECTORY}/stale"
LOCKFILE = "lockfileVersion: '9.0'\n"
STALE_INSTALLED_LOCKFILE = "lockfileVersion: '9.0'\n# stale installed copy\n"


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create both disposable project trees and stage their lockfiles."""
    yield op(
        files.directory,
        name="Create the synced project's installed-lockfile directory",
        path=f"{SYNCED_DIRECTORY}/node_modules/.pnpm",
        mode="0755",
    )
    yield op(
        files.install,
        name="Stage the synced project's current lockfile",
        content=LOCKFILE,
        dest=f"{SYNCED_DIRECTORY}/pnpm-lock.yaml",
        mode="0644",
    )
    yield op(
        files.install,
        name="Stage the synced project's installed lockfile",
        content=LOCKFILE,
        dest=f"{SYNCED_DIRECTORY}/node_modules/.pnpm/lock.yaml",
        mode="0644",
    )
    yield op(
        files.directory,
        name="Create the stale project's installed-lockfile directory",
        path=f"{STALE_DIRECTORY}/node_modules/.pnpm",
        mode="0755",
    )
    yield op(
        files.install,
        name="Stage the stale project's current lockfile",
        content=LOCKFILE,
        dest=f"{STALE_DIRECTORY}/pnpm-lock.yaml",
        mode="0644",
    )
    yield op(
        files.install,
        name="Stage the stale project's differing installed lockfile",
        content=STALE_INSTALLED_LOCKFILE,
        dest=f"{STALE_DIRECTORY}/node_modules/.pnpm/lock.yaml",
        mode="0644",
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove both disposable project trees (``rm -rf``, idempotent)."""
    yield op(
        files.directory,
        name="Remove the example project directories",
        path=PROJECT_DIRECTORY,
        present=False,
    )


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        hosts = [Host.from_inventory(entry) for entry in inventory]

        print("\n== Staging the example projects ==")
        await run(inventory, bootstrap)
        ok = False
        try:
            synced = await gather_fact(
                hosts, PnpmModulesUpToDate, directory=SYNCED_DIRECTORY
            )
            stale = await gather_fact(
                hosts, PnpmModulesUpToDate, directory=STALE_DIRECTORY
            )
            for host in hosts:
                print(
                    f"== {host.name}: pnpm.PnpmModulesUpToDate "
                    f"({SYNCED_DIRECTORY}) =="
                )
                print(json.dumps(synced[host.name], indent=2))
                print(
                    f"== {host.name}: pnpm.PnpmModulesUpToDate "
                    f"({STALE_DIRECTORY}) =="
                )
                print(json.dumps(stale[host.name], indent=2))
            ok = True
        finally:
            print("\n== Cleaning up the example projects ==")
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
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
