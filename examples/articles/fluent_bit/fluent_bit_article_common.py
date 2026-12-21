# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading and preview/apply for the Fluent Bit article.

The helper fixes ``SUPPORTED_FAMILIES`` to ``Ubuntu`` and ``RedHat`` -- Alpine
is excluded because no apk branch carries ``fluent-bit`` and the vendor
publishes no Alpine lane -- and ``load_inventory`` keeps only those families
while rejecting non-SSH connectors, treating an empty selection as a no-op.
``is_ubuntu_or_redhat`` is the shared family guard, ``parser`` adds the
optional ``--apply``, and ``execute`` previews a dry ``run`` plan then applies
on request.
"""

import argparse
import json
from pathlib import Path

from reemote import format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# The families the article deploys to, matching the ``caddy`` walkthrough's
# scope. Both publish a vendor repository under ``packages.fluentbit.io`` and
# both ship the systemd unit the service and inspection scripts manage, and both
# escalate through ``sudo``. Alpine is deliberately absent, and not as an
# environment caveat: the apk indexes carry no ``fluent-bit`` package on any
# current branch (main, community and testing all answer "No matching packages
# found"), and the vendor publishes no Alpine lane, so the collector cannot be
# installed there at all.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts")
    return cli


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [entry for entry in inventory if entry["family"] in SUPPORTED_FAMILIES]
    # An inventory with no supported host is a valid no-op.
    if any(
        entry["connection"].get("connector", "ssh") != "ssh" for entry in selected
    ):
        raise ValueError("use persistent SSH hosts for the Fluent Bit examples")
    return selected


def is_ubuntu_or_redhat(host):
    """Run a family-invariant request on either supported family, never on Alpine."""
    return host.family in SUPPORTED_FAMILIES


async def execute(inventory, deploy, *, apply_changes):
    if not inventory:
        print("No Ubuntu or RedHat hosts in the inventory; nothing to do.")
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
