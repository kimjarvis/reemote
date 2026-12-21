# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Inventory and preview/apply plumbing for the Ansible migration article.

The examples select Ubuntu hosts from the repository inventory. Plain deploys
preview by default; barrier-bearing deploys use the one-wave dry preview. Every
mutation requires an explicit ``--apply``.
"""

import argparse
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    ApplyReport,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    run,
    run_waves,
    validate_inventory,
)
from reemote.stages import StageItem

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
Deploy = Callable[[Host], Generator[OperationRequest]]
WaveDeploy = Callable[[Host], Generator[StageItem]]


def _load_ubuntu_inventory() -> list[dict]:
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    ubuntu = [entry for entry in inventory if entry["family"] == "Ubuntu"]
    # An inventory with no Ubuntu host is a valid no-op.
    return ubuntu



def parse_apply_flag(description: str) -> bool:
    """Require an explicit opt-in before changing a real host."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="apply the previewed changes (default: preview only)",
    )
    return parser.parse_args().apply


async def execute(deploy: Deploy, *, apply_changes: bool) -> ApplyReport | None:
    """Preview a request-only deploy, then apply it only after opt-in."""
    try:
        inventory = _load_ubuntu_inventory()
        print("== Ubuntu inventory ==")
        print(", ".join(entry["host"] for entry in inventory))
        if not inventory:
            print("\nNo Ubuntu hosts in the inventory; nothing to do.")
            return None
        plans, report, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (read-only) ==")
        print(format_plan(plans))
        assert report is None
        if not apply_changes:
            print("\nPreview only; pass --apply to change the host.")
            return None
        _plans, report, _hosts = await run(inventory, deploy)
        assert report is not None
        print("\n== Applied ==")
        print(format_log(report, show_commands=True))
        return report
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


async def execute_waves(
    deploy: WaveDeploy, *, apply_changes: bool
) -> ApplyReport | None:
    """Preview one wave of a barrier-bearing deploy, then apply after opt-in."""
    return await _execute_waves(lambda _inventory: deploy, apply_changes=apply_changes)


async def execute_waves_factory(
    deploy_factory: Callable[[list[dict]], WaveDeploy],
    *,
    apply_changes: bool,
) -> ApplyReport | None:
    """Build a barrier-bearing deploy inside the guarded runner."""
    return await _execute_waves(deploy_factory, apply_changes=apply_changes)


async def _execute_waves(
    deploy_factory: Callable[[list[dict]], WaveDeploy],
    *,
    apply_changes: bool,
) -> ApplyReport | None:
    try:
        inventory = _load_ubuntu_inventory()
        deploy = deploy_factory(inventory)
        print("== Ubuntu inventory ==")
        print(", ".join(entry["host"] for entry in inventory))
        if not inventory:
            print("\nNo Ubuntu hosts in the inventory; nothing to do.")
            return None
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== One-wave preview (read-only) ==")
        print(report.tree(show_commands=True))
        if not apply_changes:
            print("\nPreview only; pass --apply to change the host.")
            return None
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Applied ==")
        print(report.tree(show_commands=True))
        return report
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
