# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, escalation and preview/apply plumbing for the logrotate article examples.

The helper loads the full inventory across Ubuntu/RedHat/Alpine (an empty one
is a valid no-op) and a ``BECOME_METHODS`` table with ``privilege_kwargs`` maps
each family to sudo or the sudo-less Alpine's doas. ``is_systemd_host`` keeps
the timer example off OpenRC Alpine hosts, ``parse_apply_flag`` is the mutating
opt-in, and ``execute`` previews a dry ``run`` plan then applies, mapping typed
inventory/command/connection/privilege errors to exit 1.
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

# The escalation tool per OS family: every managed write lands under root-owned
# /etc, /var/log or /usr/local/sbin, but a stock Alpine image ships no sudo at
# all -- only a passwordless doas -- so the sudo-only spelling that works on
# Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def _load_inventory() -> list[dict]:
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    # Every family takes part -- nothing is filtered out by family here.
    # An empty inventory is a valid no-op.
    return inventory


INVENTORY = _load_inventory()


def is_systemd_host(host: Host) -> bool:
    """Keep the timer example off hosts that have no ``logrotate.timer`` unit.

    ``logrotate.service`` reconciles a systemd timer; the Alpine demo hosts boot
    OpenRC and schedule logrotate from cron, so they carry no ``systemctl`` and
    cannot run this operation. It is a capability block, not a missing package,
    so provisioning cannot lift it -- every other example in the suite runs on
    all three families.
    """
    return host.family != "Alpine"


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
        print("== Inventory (Ubuntu, RedHat and Alpine hosts) ==")
        print(", ".join(f"{entry['host']} ({entry['family']})" for entry in INVENTORY))

        if not INVENTORY:
            print("\nEmpty inventory; nothing to do.")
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
