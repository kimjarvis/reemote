# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading and preview/apply for the systemd_networkd article."""

import argparse
import json
from pathlib import Path

from reemote import format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# The directory ``systemd_networkd`` manages, and every bare unit filename the
# article writes. ``network_unit`` takes the bare name and always writes under
# this directory, so ``NetworkdUnits`` (keyed by basename) and the removal loop
# in the cleanup script name exactly this set. The numeric prefixes only order
# the sidebar-style reading of the directory; networkd applies *every* matching
# file, so the names also keep each example's ``[Match]`` on its own device.
NETWORK_DIR = "/etc/systemd/network"
STATIC_UNIT = "60-reemote-eth1.network"
LAB_UNITS = ("60-reemote-lab0.network", "60-reemote-lab1.network")
DHCP_UNITS = ("60-reemote-dhcp-eth2.network", "90-reemote-lan99.link")
BOND_UNITS = (
    "61-reemote-rmbond0.netdev",
    "61-reemote-rmvlan110.netdev",
    "61-reemote-rmbr0.netdev",
    "62-reemote-eth3.network",
    "62-reemote-eth4.network",
    "63-reemote-rmbond0.network",
    "63-reemote-rmvlan110.network",
    "63-reemote-rmbr0.network",
)
MANAGED_UNITS = (STATIC_UNIT, *LAB_UNITS, *DHCP_UNITS, *BOND_UNITS)
MANAGED_PATHS = tuple(f"{NETWORK_DIR}/{name}" for name in MANAGED_UNITS)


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
        raise ValueError("use persistent SSH hosts for the systemd_networkd examples")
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
