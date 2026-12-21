# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory and preview/apply plumbing for the Linux article examples.

Every script selects the repository's real SSH inventory entries across all three
OS families (Ubuntu, RedHat and Alpine). Mutating scripts preview by default and
require ``--apply`` before changing a real host. Reboot is additionally guarded by
its own ``--confirm-reboot`` flag.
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
    apk,
    apt,
    dnf,
    format_log,
    format_plan,
    run,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
Deploy = Callable[[Host], Generator[OperationRequest]]

# The escalation tool per OS family: root-owned state needs elevation, but a stock
# Alpine image ships no sudo at all -- only a passwordless doas -- so the sudo-only
# spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The package-install operation and the single-package info fact per family, so a
# deploy or gather picks apt/dnf/apk from static inventory data, never a live fact.
PACKAGE_OPERATIONS = {
    "Ubuntu": apt.packages,
    "RedHat": dnf.packages,
    "Alpine": apk.packages,
}
PACKAGE_FACTS = {
    "Ubuntu": apt.DebPackage,
    "RedHat": dnf.RpmPackage,
    "Alpine": apk.ApkPackage,
}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool (sudo or doas)."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def static_family(host: Host) -> str:
    """Read the static family from current Reemote or published 0.1.4."""
    return getattr(host, "family", None) or host.extra["family"]


def _load_inventory() -> list[dict]:
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    # Every OS family the inventory holds takes part; only the connection kind is
    # checked, since the scripts elevate root-owned state through a persistent host.
    if any(entry["connection"].get("connector", "ssh") != "ssh" for entry in inventory):
        raise ValueError("use persistent SSH hosts for the Linux article examples")
    # An empty inventory is a valid no-op.
    return inventory


INVENTORY = _load_inventory()


def parse_apply_flag(description: str, argv: list[str] | None = None) -> bool:
    """Parse the explicit opt-in to mutating the real inventory hosts."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="apply the previewed changes (default: preview only)",
    )
    return parser.parse_args(argv).apply


async def execute(deploy: Deploy, *, apply_changes: bool) -> ApplyReport | None:
    """Preview over SSH, then apply only when explicitly requested."""
    try:
        print("== Inventory ==")
        print(", ".join(entry["host"] for entry in INVENTORY))

        if not INVENTORY:
            print("\nNo hosts in the inventory; nothing to do.")
            return None
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("\n== Plan (prepare phase, read-only) ==")
        print(format_plan(plans))
        assert report is None

        if not apply_changes:
            print("\nPreview only; pass --apply to change the host.")
            return None

        _plans, report, _hosts = await run(INVENTORY, deploy)
        print("\n== Applied ==")
        assert report is not None
        print(format_log(report, show_commands=True))
        return report
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
