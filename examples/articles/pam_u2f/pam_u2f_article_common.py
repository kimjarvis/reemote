# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory and preview/apply plumbing for the pam-u2f article examples.

The article runs across every family in the inventory: the PAM stack, the
``/etc/security`` config file and the ``pam_u2f`` package all exist on Ubuntu,
RedHat and Alpine, and the module's own install operation already dispatches
``apt-get``/``dnf``/``apk``. The single family boundary is the ``sshd`` restart
example, which drives a systemd unit that the OpenRC Alpine hosts do not have.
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

# The escalation tool per OS family: every managed file is root-owned, so each
# request elevates, but a stock Alpine image ships no sudo -- only a
# passwordless doas -- so the sudo-only spelling is not portable.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` combines ``sudo``, ``su`` and ``doas`` in the fixed order doas then
    sudo then su, so exactly one is ever set here; an unknown family falls back
    to ``sudo``. The run-as user and any password stay in the inventory.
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
    """``systemd.service`` drives a real unit only on the systemd families.

    The OpenRC Alpine hosts manage sshd through ``rc-service`` instead, so the
    restart example skips them -- a capability block, not a missing package.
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
        print(
            ", ".join(
                f"{entry['host']} ({entry['family']})" for entry in INVENTORY
            )
        )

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
        print(format_log(report))
        return report
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
