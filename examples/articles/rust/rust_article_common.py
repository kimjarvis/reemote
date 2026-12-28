# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared real-host inventory and preview/apply helpers for the Rust article.

Every script selects Ubuntu and RedHat entries from the repository inventory.
Mutating scripts preview by default and require ``--apply``. The rustup role uses
``run_waves`` because its package installs are separated from its toolchain work
by a fact barrier.
"""

import argparse
import json
import sys
from collections.abc import Callable, Coroutine, Generator
from pathlib import Path
from typing import Any

from reemote import (
    ApplyReport,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    WaveReport,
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
Provisioner = Callable[[list[dict[str, Any]]], Coroutine[Any, Any, None]]


def _with_host_key_verification(entry: dict) -> dict:
    """Omit legacy null overrides so AsyncSSH keeps host-key checking enabled."""
    connection = dict(entry["connection"])
    if "known_hosts" in connection and connection["known_hosts"] is None:
        del connection["known_hosts"]
    return {**entry, "connection": connection}


def _load_rust_inventory() -> list[dict]:
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    rust = [entry for entry in inventory if entry["family"] in ("Ubuntu", "RedHat")]
    # An inventory with no Ubuntu or RedHat host is a valid no-op.
    return [_with_host_key_verification(entry) for entry in rust]


INVENTORY = _load_rust_inventory()


def parse_apply_flag(description: str) -> bool:
    """Require an explicit opt-in before changing a real host."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="apply the previewed changes (default: preview only)",
    )
    return parser.parse_args().apply


async def execute(
    deploy: Deploy, *, apply_changes: bool, provision: Provisioner | None = None
) -> ApplyReport | None:
    """Preview a request-only deploy, then apply it only after opt-in.

    ``provision`` is an optional prerequisite step -- the crates example passes
    the Rust article's sibling ``provision_cargo``. It runs before the preview, not
    only before the apply, because the plan is gathered from real facts: on a host
    without the tool the *read-only* phase is what fails, before any opt-in. A
    provisioner takes this selected inventory and is idempotent, so a host that
    already carries the tool plans no change and sends nothing.
    """
    try:
        print("== Rust inventory ==")
        print(", ".join(entry["host"] for entry in INVENTORY))
        if not INVENTORY:
            print("\nNo Ubuntu or RedHat hosts in the inventory; nothing to do.")
            return None
        if provision is not None:
            print(f"\n== Provisioning ({provision.__name__}) ==")
            await provision(INVENTORY)
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("\n== Plan (read-only) ==")
        print(format_plan(plans))
        assert report is None
        if not apply_changes:
            print("\nPreview only; pass --apply to change the hosts.")
            return None
        _plans, report, _hosts = await run(INVENTORY, deploy)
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
    deploy_factory: Callable[[], WaveDeploy], *, apply_changes: bool
) -> WaveReport | None:
    """Preview the first wave of a barrier-bearing role, then apply after opt-in."""
    try:
        deploy = deploy_factory()
        print("== Rust inventory ==")
        print(", ".join(entry["host"] for entry in INVENTORY))
        if not INVENTORY:
            print("\nNo Ubuntu or RedHat hosts in the inventory; nothing to do.")
            return None
        report, _hosts = await run_waves(INVENTORY, deploy, dry=True)
        print("\n== One-wave preview (read-only) ==")
        print(report.tree(show_commands=True))
        if not apply_changes:
            print("\nPreview only; pass --apply to change the hosts.")
            return None
        report, _hosts = await run_waves(INVENTORY, deploy)
        print("\n== Applied ==")
        print(report.tree(show_commands=True))
        return report
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
