# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``pnpm.PnpmOutdated`` for one project on the demo hosts.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``),
validates it up front with ``validate_inventory``, stages a disposable
user-owned project under ``/tmp`` whose manifest pins an outdated dependency,
prints each host's pending package updates as JSON, and removes the project
again in a ``finally`` cleanup deploy. pnpm answers from the manifest, so
neither a ``pnpm-lock.yaml`` nor ``node_modules`` has to exist yet.

Every entry reports the ``current`` version pnpm records (installed, or
resolved from the manifest when nothing is installed yet), the newest version
allowed by the manifest's range (``wanted``), the newest published version
(``latest``), the manifest ``dependency_type``, and whether pnpm marks the
package ``is_deprecated``. pnpm exits 1 when updates exist; the fact treats that
as a successful answer. A deprecation-only entry can have ``current == latest``
and is still reported so callers can inspect it without running an update.

The read uses the connecting user's own ``/tmp`` project and therefore runs
unprivileged; pass ``sudo=True`` (or ``su``/``doas``) for a root-owned project.
This example assumes pnpm is already provisioned on every host: run the
standalone ``provision_pnpm.py --inventory inventory.json --present True``
first. It does not provision pnpm itself and covers all three supported
families.

Run it with::

    uv run python examples/modules/pnpm/pnpm_outdated.py --inventory inventory.json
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
    PnpmOutdated,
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

# The disposable project this example stages and removes again. Under the
# connecting user's /tmp so the whole cycle is unprivileged on every family.
PROJECT_DIRECTORY = "/tmp/reemote-pnpm-example-outdated"
PROJECT_MANIFEST = f"{PROJECT_DIRECTORY}/package.json"
PROJECT_PACKAGE_JSON = (
    "{\n"
    '  "name": "reemote-pnpm-outdated-demo",\n'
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

        print("\n== Staging the example project ==")
        await run(inventory, bootstrap)
        ok = False
        try:
            outdated = await gather_fact(
                hosts, PnpmOutdated, directory=PROJECT_DIRECTORY
            )
            for host in hosts:
                print(f"== {host.name}: pnpm.PnpmOutdated ==")
                print(json.dumps(outdated[host.name], indent=2))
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
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
