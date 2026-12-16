# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure an Incus storage pool on real SSH hosts.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Incus is already provisioned on the hosts: run the standalone
``provision_incus.py --inventory inventory.json --present True`` first. This
example does not provision Incus itself and only imports utility functions from
that script. No family guard filters the inventory: Incus reaches every demo
family, from the Ubuntu and Alpine repositories and from the Copr the project
documents on Enterprise Linux.

``incus.ensure_storage_pool`` reads ``IncusStoragePools``. A missing pool is
created with ``incus storage create`` using the requested driver and config; an
existing pool updates only explicitly requested mutable config keys whose values
differ. The ``source`` key is creation-only, so a differing source raises
``OperationError`` instead of emitting an invalid update. Unrequested keys are
preserved, and changing an existing pool's driver is not attempted. The example
uses a ``dir`` pool under ``/var/lib/incus`` with source and rsync compression.

The branch-free deploy exercises the creation, reconciliation and no-op paths:
it creates the pool with ``rsync.compression=true``, repeats the request to show
convergence, then requests ``rsync.compression=false`` with the explicit default
project so the update path and the ``--project`` flag both run, and repeats that
request to show convergence again. Requests are escalated with the family's own
tool: ``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine, whose demo image ships
no sudo at all. During prepare, where nothing is sent, requests may plan changes;
during apply each mutation is visible to the next request through the fresh
per-step fact cache.

``main`` prints a dry-run plan followed by the real apply log (``--check`` stops
after the plan and makes no host changes). The apply creates or updates a pool,
so review the plan first. The script is self-restoring: its ``finally`` pass
deletes the example pool through an elevated ``Shell`` action (the module has no
delete operation) after a real apply, never under ``--check``. ``run`` closes
every connection it opens.

Run it with::

    uv run python examples/modules/incus/incus_ensure_storage_pool.py --inventory inventory.json
"""

import asyncio
import json
import shlex
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    format_log,
    format_plan,
    gather_action,
    incus,
    op,
    run,
    validate_inventory,
)

# The Incus provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_incus`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_incus import inventory_parser

POOL_NAME = "reemote-example"
SOURCE = "/var/lib/incus/storage-pools/reemote-example"
CONFIG = (
    ("source", SOURCE),
    ("rsync.compression", "true"),
)
UPDATED_CONFIG = (
    ("source", SOURCE),
    ("rsync.compression", "false"),
)
CLEANUP_SCRIPT = (
    "command -v incus >/dev/null 2>&1 || exit 0; "
    f"if incus storage show {shlex.quote(POOL_NAME)} >/dev/null 2>&1; then "
    f"incus storage delete {shlex.quote(POOL_NAME)}; fi"
)
CLEANUP_COMMAND = f"sh -c {shlex.quote(CLEANUP_SCRIPT)}"

# The escalation tool per OS family: the admin socket is root-owned, so the
# requests need elevation -- but a stock Alpine image ships no sudo at all,
# only a passwordless doas, so the sudo-only spelling that works on Ubuntu and
# RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure, reconcile and re-check the example pool without branching."""
    become = privilege_kwargs(host.family)
    yield op(
        incus.ensure_storage_pool,
        name="Ensure example storage pool",
        pool_name=POOL_NAME,
        driver="dir",
        config=CONFIG,
        **become,
    )
    yield op(
        incus.ensure_storage_pool,
        name="Ensure example storage pool (again)",
        pool_name=POOL_NAME,
        driver="dir",
        config=CONFIG,
        **become,
    )
    yield op(
        incus.ensure_storage_pool,
        name="Reconcile the example storage pool config",
        pool_name=POOL_NAME,
        driver="dir",
        config=UPDATED_CONFIG,
        project="default",
        **become,
    )
    yield op(
        incus.ensure_storage_pool,
        name="Re-run storage pool reconcile (no-op)",
        pool_name=POOL_NAME,
        driver="dir",
        config=UPDATED_CONFIG,
        project="default",
        **become,
    )


async def _cleanup(entries: list[dict[str, Any]]) -> None:
    """Delete the example pool on every host, elevated per family."""
    for family, method in BECOME_METHODS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if not group:
            continue
        hosts = [Host.from_inventory(entry) for entry in group]
        try:
            results = await gather_action(
                hosts, Shell, command=CLEANUP_COMMAND, **{method: True}
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    CLEANUP_COMMAND,
                    result["exit_status"],
                    result["stderr"],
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
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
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
            print("\n== Restore pass (delete the example storage pool) ==")
            try:
                await _cleanup(inventory)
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
