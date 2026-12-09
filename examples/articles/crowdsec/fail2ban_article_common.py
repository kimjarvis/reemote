# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared real-Ubuntu inventory and preview-first article plumbing.

The Fail2ban half of the article shares this helper, which loads only
persistent Ubuntu SSH hosts (a non-Ubuntu or container connection is rejected)
and returns an empty list as a valid no-op when none are tagged. It provides
``argument_parser`` with an ``--apply`` opt-in, an ``execute`` that runs a dry
plan then applies on request, and ``checked_action`` for read-only host
commands that must abort the workflow on a non-zero exit.
"""

import argparse
import json
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    Shell,
    format_log,
    format_plan,
    gather_action,
    run,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"


def load_inventory():
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [entry for entry in inventory if entry["family"] == "Ubuntu"]
    # An inventory with no Ubuntu host is a valid no-op.
    if any(entry["connection"].get("connector", "ssh") != "ssh" for entry in selected):
        raise InventoryError("these examples require persistent Ubuntu SSH hosts")
    return selected


INVENTORY = load_inventory()


def is_ubuntu(host):
    return host.family == "Ubuntu"


def argument_parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--apply", action="store_true", help="apply after previewing")
    return parser


async def execute(deploy, *, apply_changes=False):
    if not INVENTORY:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    plans, report, _ = await run(INVENTORY, deploy, dry=True)
    print(format_plan(plans))
    assert report is None
    if not apply_changes:
        print("Preview only; pass --apply to change the hosts.")
        return None
    _, report, _ = await run(INVENTORY, deploy)
    assert report is not None
    print(format_log(report))
    return report


async def checked_action(command):
    """A read-only check outside deploy; nonzero exits must stop the workflow."""
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    results = await gather_action(hosts, Shell, command=command, sudo=True)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise RuntimeError(
                f"{name}: {command}: {result['stderr']} {result['stdout']}"
            )
    return results
