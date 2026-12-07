# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared paths, SSH inventory selection and preview/apply for the files lab."""

import argparse
import json
from pathlib import Path

from reemote import format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
USER_DIR = "/tmp/reemote-files-article"
ROOT_DIR = "/etc/reemote-files-article"
LOG_FILE = f"{ROOT_DIR}/logs/app.log"
USER_CONFIG = f"{USER_DIR}/client.conf"
ROOT_CONFIG = f"{ROOT_DIR}/server.conf"
SCRIPT_FILE = f"{ROOT_DIR}/worker.sh"
TEMPLATE_FILE = f"{ROOT_DIR}/app.ini"
LINKS = (f"{ROOT_DIR}/current", f"{ROOT_DIR}/enabled")
RELEASE_FILE = f"{ROOT_DIR}/release.txt"
HARD_LINK = f"{ROOT_DIR}/release-hard.txt"
MANAGED_FILES = (
    f"{USER_DIR}/hello.txt", f"{USER_DIR}/host.txt",
    f"{USER_DIR}/worker.sh", USER_CONFIG, LOG_FILE,
    ROOT_CONFIG, SCRIPT_FILE, TEMPLATE_FILE, RELEASE_FILE, HARD_LINK,
)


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
    if any(entry["connection"].get("connector", "ssh") != "ssh" for entry in selected):
        raise ValueError("use persistent SSH hosts for the files examples")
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
