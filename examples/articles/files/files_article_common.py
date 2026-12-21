# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared paths, SSH inventory selection, escalation and preview/apply for the files lab.

The helper fixes the lab paths (login-writable ``USER_DIR`` and root-owned
``ROOT_DIR`` files plus ``MANAGED_FILES``) and a ``BECOME_METHODS`` table that
maps each family to its escalation tool -- ``sudo`` on Ubuntu/RedHat, ``doas``
on the sudo-less Alpine -- surfaced through ``privilege_kwargs`` so exactly one
is ever set. ``load_inventory`` keeps every family but rejects any non-SSH
connector, and ``execute`` prints a dry plan then applies on ``--apply``,
treating an empty inventory as a no-op.
"""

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

# The escalation tool per OS family: the protected-file requests need root, but a
# stock Alpine image ships no sudo at all -- only a passwordless doas -- so the
# sudo-only spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts")
    return cli


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    # Every family the inventory holds takes part -- nothing is filtered out by
    # family here. Only the connection kind is checked, since the lab writes
    # root-owned files through a persistent host's privilege policy.
    if any(entry["connection"].get("connector", "ssh") != "ssh" for entry in inventory):
        raise ValueError("use persistent SSH hosts for the files examples")
    return inventory


async def execute(inventory, deploy, *, apply_changes):
    if not inventory:
        print("No hosts in the inventory; nothing to do.")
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
