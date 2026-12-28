# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision OpenZFS through the ``zfs.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/zfs/provision_zfs.py``. It accepts the same
``--inventory`` and ``--present`` parameters and prints the same user-facing
messages, but resolves the wave's ``present`` role variable and delegates the
per-host work to :func:`reemote.provision.zfs.provision` through
:func:`reemote.run_waves`::

    uv run python examples/waves/zfs/provision.py --inventory inventory.json --present True

Use ``--present False`` to deprovision.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.provision import zfs

# Families the zfs examples cover; Alpine is deliberately absent because its
# demo kernel ships no OpenZFS module.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
ZFS_PROVISION_ROLE = "zfs.provision"

#: Label of the RedHat kernel capability-probe barrier in the wave report.
CAPABILITY_PROBE_NAME = "Probe kernel ZFS module support"

#: Label of the pool teardown barrier in the wave report.
POOL_TEARDOWN_NAME = "Tear down the tank pool and storage"

#: What the guarded pool teardown prints for a host whose module the kernel
#: would not release.
HELD_MARKER = "MODULE HELD"

#: Stand-in reason for a blocked host whose probe printed no stdout line.
BLOCKED_REASON = "no zfs-kmod build matches the running kernel"


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the zfs examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def _resolved_vars(inventory: list[dict[str, Any]], present: bool):
    """Resolve the wave's role variables with the CLI flag as the override."""
    return resolve_vars(
        zfs.ZfsProvisionVars,
        ZFS_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def _blocked_reasons(report: Any) -> dict[str, str]:
    """The hosts the wave's kernel capability probe set aside, with reasons.

    The wave returns a blocked RedHat host before it installs anything; its
    capability probe barrier record carries the probe's non-zero result. The
    reason is the last non-empty stdout line (what the probe prints as its
    verdict), falling back to :data:`BLOCKED_REASON` when the host failed
    silently.
    """
    blocked: dict[str, str] = {}
    for record in getattr(report, "records", ()):
        barrier = getattr(record, "barrier", None)
        if getattr(barrier, "name", "") != CAPABILITY_PROBE_NAME:
            continue
        outcome = getattr(record, "outcome", None)
        if not isinstance(outcome, dict) or outcome.get("exit_status", 0) == 0:
            continue
        lines = [
            line.strip()
            for line in (outcome.get("stdout") or "").splitlines()
            if line.strip()
        ]
        blocked[record.host] = lines[-1] if lines else BLOCKED_REASON
    return blocked


def _held_hosts(report: Any) -> dict[str, str]:
    """Map each host whose module the kernel retained to the detail it reported.

    The guarded pool teardown prints :data:`HELD_MARKER` with the module's
    reference count when ``modprobe -r zfs`` refuses; that is reported, not
    failed. The barrier record carries the teardown's stdout.
    """
    held: dict[str, str] = {}
    for record in getattr(report, "records", ()):
        barrier = getattr(record, "barrier", None)
        if getattr(barrier, "name", "") != POOL_TEARDOWN_NAME:
            continue
        outcome = getattr(record, "outcome", None)
        if not isinstance(outcome, dict):
            continue
        for line in (outcome.get("stdout") or "").splitlines():
            if line.startswith(HELD_MARKER):
                held[record.host] = (
                    line.removeprefix(HELD_MARKER).strip() or "refcnt unknown"
                )
    return held


def _print_blocked(inventory: list[dict[str, Any]], report: Any) -> None:
    """Print one ``== Skipped (host): reason ==`` line per blocked host."""
    blocked = _blocked_reasons(report)
    for entry in inventory:
        name = entry["host"]
        if name in blocked:
            print(f"== Skipped ({name}): {blocked[name]} ==")


async def provision_zfs(inventory: list[dict[str, Any]]) -> None:
    """Install OpenZFS, load its module and create the ``tank`` pool."""
    report, _hosts = await run_waves(
        inventory, zfs.provision(_resolved_vars(inventory, True))
    )
    _print_blocked(inventory, report)


async def deprovision_zfs(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """Remove OpenZFS, its pool and storage; return hosts that kept the module."""
    report, _hosts = await run_waves(
        inventory, zfs.provision(_resolved_vars(inventory, False))
    )
    return _held_hosts(report)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether OpenZFS should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} OpenZFS on: "
        f"{', '.join(hosts)} =="
    )
    held: dict[str, str] = {}
    try:
        if args.present:
            await provision_zfs(inventory)
        else:
            held = await deprovision_zfs(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== zfs ready (zpool list shows a 'tank' pool; zfs get runs) ==")
    else:
        if held:
            detail = ", ".join(
                f"{name} ({refcnt})" for name, refcnt in sorted(held.items())
            )
            print(f"== Held (zfs module retained, no pools left): {detail} ==")
        print("== zfs removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
