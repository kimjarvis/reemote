# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory and preview/apply plumbing for the website article examples.

The helper loads the Ubuntu and RedHat persistent SSH inventory entries from the
repo-root inventory file (an empty selection is a valid no-op): nginx installs
through apt on the former and dnf on the latter, so both families run, while
Alpine is left out because the article's nginx stack is written for the two
systemd families. ``parse_apply_flag`` is the mutating opt-in, and ``execute``
prints the plan of a dry ``run`` then applies on request, mapping inventory,
command, connection and privilege errors to a clean exit code. The website
scripts import ``INVENTORY``, ``execute`` and the family predicates from it.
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
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
Deploy = Callable[[Host], Generator[OperationRequest]]

# The families the article's stack is written for: apt and the Debian nginx
# packaging on ``Ubuntu``, dnf and the Enterprise Linux nginx packaging on
# ``RedHat``. Alpine is deliberately absent -- its nginx ships neither the
# ``sites-enabled`` layer this article teaches nor the ``nginx.conf`` the
# examples assume.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")


def _load_supported_inventory() -> list[dict]:
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    supported = [entry for entry in inventory if entry["family"] in SUPPORTED_FAMILIES]
    # An inventory with no supported host is a valid no-op.
    return supported


INVENTORY = _load_supported_inventory()


def is_ubuntu(host: Host) -> bool:
    """Restrict an apt-only request (index refresh, the Debian layout) to Ubuntu."""
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """Restrict a dnf-only or SELinux-only request to RedHat hosts."""
    return host.family == "RedHat"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Run a family-invariant request on either supported family, never on Alpine."""
    return host.family in SUPPORTED_FAMILIES


def parse_apply_flag(description: str, argv: list[str] | None = None) -> bool:
    """Parse the explicit opt-in to changing the real inventory hosts."""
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
        print("== Ubuntu/RedHat inventory ==")
        print(", ".join(entry["host"] for entry in INVENTORY))
        if not INVENTORY:
            print("\nNo Ubuntu or RedHat hosts in the inventory; nothing to do.")
            return None
        plans, report, _ = await run(INVENTORY, deploy, dry=True)
        print("\n== Plan (prepare phase, read-only) ==")
        print(format_plan(plans))
        assert report is None
        if not apply_changes:
            print("\nPreview only; pass --apply to change the hosts.")
            return None
        _, report, _ = await run(INVENTORY, deploy)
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
