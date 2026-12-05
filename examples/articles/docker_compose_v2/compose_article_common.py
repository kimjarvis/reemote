# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared SSH inventory, project identity and preview-first article runner."""

import argparse
import json
from pathlib import Path

from reemote import InventoryError, format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
PROJECT_DIRECTORY = "/opt/reemote-compose-article"
PROJECT_NAME = "reemote-compose-article"
COMPOSE_FILES = (
    f"{PROJECT_DIRECTORY}/compose.yaml",
    f"{PROJECT_DIRECTORY}/compose.production.yaml",
)
HEALTH_URL = "http://127.0.0.1:18080/health"


def load_inventory(path=INVENTORY_PATH):
    inventory = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [entry for entry in inventory if entry["family"] == "Ubuntu"]
    # An inventory with no Ubuntu host is a valid no-op.
    if any(entry["connection"].get("connector", "ssh") != "ssh" for entry in selected):
        raise InventoryError("These examples require persistent Ubuntu SSH hosts")
    return selected


INVENTORY = load_inventory()


def is_ubuntu(host):
    return host.family == "Ubuntu"


def parse_args(description, argv=None, *, releases=False, read_only=False):
    parser = argparse.ArgumentParser(description=description)
    if not read_only:
        parser.add_argument(
            "--apply", action="store_true", help="apply after previewing"
        )
    if releases:
        parser.add_argument("--release", choices=("v1", "v2"), default="v1")
    return parser.parse_args(argv)


async def execute(deploy, *, apply_changes=False, inventory=None):
    targets = INVENTORY if inventory is None else inventory
    print("Hosts:", ", ".join(entry["host"] for entry in targets))
    if not targets:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    plans, report, _ = await run(targets, deploy, dry=True)
    print(format_plan(plans))
    assert report is None
    if not apply_changes:
        print("Preview only; pass --apply to change these hosts.")
        return None
    _, report, _ = await run(targets, deploy)
    assert report is not None
    print(format_log(report))
    return report
