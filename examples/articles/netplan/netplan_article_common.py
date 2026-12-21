# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading and preview/apply for the netplan article.

The helper fixes the drop-ins the article owns (``STATIC_DROPIN``,
``LAB_DROPIN``, ``DHCP_DROPINS``, ``VLAN_DROPIN``, gathered in
``MANAGED_DROPINS``) so the vendor ``50-cloud-init`` is never rewritten.
``load_inventory`` keeps only ``Ubuntu`` SSH hosts (an empty set is a valid no-
op) and rejects non-SSH connectors; ``parser`` adds the ``--apply`` opt-in and
``execute`` previews a dry plan then applies on request.
"""

import argparse
import json
from pathlib import Path

from reemote import format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# Every drop-in the article manages. Each example owns one numbered file, so the
# vendor's ``50-cloud-init.yaml`` is never rewritten and ``NetplanFiles`` reports
# the files in the lexicographic order the generator merges them.
STATIC_DROPIN = "/etc/netplan/60-reemote-static.yaml"
LAB_DROPIN = "/etc/netplan/60-reemote-lab.yaml"
DHCP_DROPINS = (
    "/etc/netplan/60-reemote-dhcp-lab3.yaml",
    "/etc/netplan/60-reemote-dhcp-lab4.yaml",
)
VLAN_DROPIN = "/etc/netplan/60-reemote-vlans.yaml"
MANAGED_DROPINS = (STATIC_DROPIN, LAB_DROPIN, *DHCP_DROPINS, VLAN_DROPIN)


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
        raise ValueError("use persistent SSH hosts for the netplan examples")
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
    print(format_log(report, show_commands=True))
    return report
