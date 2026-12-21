# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared paths, persistent SSH inventory, and dependency-aware preview/apply.

The helper fixes the lab layout constants -- the reserved directory, venv,
requirements path, managed Python version and the pinned packages and tools --
and loads Ubuntu-only persistent SSH inventory (an empty selection is a valid
no-op). ``execute`` takes named stages, previewing each and stopping at the
first changed one so a later stage never probes a missing downstream
prerequisite, applying stage by stage only under ``--apply``.
"""

import argparse
import json
from pathlib import Path

from reemote import format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
LAB = "/tmp/reemote-uv-article"
VENV = f"{LAB}/venv"
REQUIREMENTS = f"{LAB}/requirements.txt"
PYTHON = "3.13"
PACKAGES = ("six==1.17.0", "packaging==25.0")
TOOLS = ("pycowsay==0.0.0.2",)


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
        raise ValueError("use persistent SSH hosts for the uv examples")
    return selected


def is_ubuntu(host):
    return host.family == "Ubuntu"


async def execute(inventory, stages, *, apply_changes):
    """Preview each stage; never probe a missing downstream prerequisite.

    In preview mode the first changed stage is the stopping point. In apply
    mode each stage is previewed and applied before the next reads real state.
    This is not one atomic transaction or a prediction of future host state.
    """
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    reports = []
    for label, deploy in stages:
        plans, report, _ = await run(inventory, deploy, dry=True)
        print(f"== Preview: {label} ==")
        print(format_plan(plans))
        assert report is None
        if apply_changes:
            _, report, _ = await run(inventory, deploy)
            assert report is not None
            print(f"== Applied: {label} ==")
            print(format_log(report, show_commands=True))
            reports.append(report)
        elif any(step.changed for steps in plans.values() for step in steps):
            print("Preview stops here; later stages need this state. Pass --apply to proceed.")
            break
    return reports
