# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared SSH inventory and preview/apply runner for the DNF article.

This helper loads ``inventory.json``, keeps only ``RedHat``-family entries and
refuses any that is not a persistent SSH host, so the DNF examples never run
against a container or another distro. It exposes ``parser`` (with an optional
``--apply`` opt-in and a ``--inventory`` override), ``is_redhat``,
``read_fact`` for standalone fact gathers that always close their hosts, and an
``execute`` that prints a dry ``run`` plan and only applies on ``--apply``,
treating an empty selection as a valid no-op.
"""

import argparse
import asyncio
import json
from pathlib import Path

from reemote import Host, format_log, format_plan, gather_fact, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts")
    return cli


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [entry for entry in inventory if entry["family"] == "RedHat"]
    if any(entry["connection"].get("connector", "ssh") != "ssh" for entry in selected):
        raise ValueError("use persistent SSH hosts for the DNF examples")
    return selected


def is_redhat(host):
    return host.family == "RedHat"


async def read_fact(inventory, fact_type):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        return await gather_fact(hosts, fact_type)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def execute(inventory, deploy, *, apply_changes):
    if not inventory:
        print("No eligible RedHat hosts in the inventory; nothing to do.")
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
