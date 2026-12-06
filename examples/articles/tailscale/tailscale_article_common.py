# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading and preview/apply for the tailscale article."""

import argparse
import json
from pathlib import Path

from reemote import format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# The paths the article's examples manage. Tailscale is installed as an ordinary
# ``tailscale`` package whose daemon unit is ``tailscaled.service``; the subnet
# router persists its forwarding through a numbered ``sysctl.d`` drop-in, and the
# raw WireGuard interface lives as ``wg0.conf`` beside its ``wg0.key``.
TAILSCALE_PACKAGE = "tailscale"
TAILSCALED_UNIT = "tailscaled"
SYSCTL_DROPIN = "/etc/sysctl.d/99-tailscale.conf"
WG_INTERFACE = "wg0"
WG_KEY_DIR = "/etc/wireguard"
WG_CONFIG = f"{WG_KEY_DIR}/{WG_INTERFACE}.conf"


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts")
    return cli


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [entry for entry in inventory if entry["family"] == "Ubuntu"]
    # An inventory with no Ubuntu host is a valid no-op.
    if any(
        entry["connection"].get("connector", "ssh") != "ssh" for entry in selected
    ):
        raise ValueError("use persistent SSH hosts for the tailscale examples")
    return selected


def is_ubuntu(host):
    return host.family == "Ubuntu"


async def execute(inventory, deploy, *, apply_changes):
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    plans, report, _ = await run(inventory, deploy, dry=True)
    print("== Preview ==")
    print(format_plan(plans))
    assert report is None
    if not apply_changes:
        print("Preview only; pass --apply to change the hosts.")
        return None
    _, report, _ = await run(inventory, deploy)
    assert report is not None
    print("== Applied ==")
    print(format_log(report))
    return report
