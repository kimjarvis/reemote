# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading and preview/apply for the sysctl article.

The helper fixes the persistent locations the article owns -- the legacy
``/etc/sysctl.conf`` and the four numbered drop-ins gathered in
``MANAGED_DROPINS`` -- so a script never rewrites configuration it does not
own. ``load_inventory`` keeps every family (sysctl is core Linux) but rejects
non-SSH connectors (an empty set is a valid no-op), ``privilege_kwargs`` maps
each family to sudo or the sudo-less Alpine's doas, and ``execute`` previews a
dry plan then applies on ``--apply``.
"""

import argparse
import json
from pathlib import Path

from reemote import format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# Every persistent location the article manages. The legacy ``/etc/sysctl.conf``
# keeps only the one keyed line ``sysctl_one_parameter`` writes, and each drop-in
# is owned by exactly one example, so the numbered ``99-`` prefix sorts after
# every vendor file and the scripts never overwrite configuration they do not
# own. ``sysctl_cleanup.py`` removes exactly these paths.
LEGACY_CONF = "/etc/sysctl.conf"
SWAPPINESS_KEY = "vm.swappiness"
NETWORK_DROPIN = "/etc/sysctl.d/99-reemote-network.conf"
SECURITY_DROPIN = "/etc/sysctl.d/99-reemote-security.conf"
FS_DROPIN = "/etc/sysctl.d/99-reemote-fs.conf"
IO_DROPIN = "/etc/sysctl.d/99-reemote-io.conf"
MANAGED_DROPINS = (NETWORK_DROPIN, SECURITY_DROPIN, FS_DROPIN, IO_DROPIN)


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts")
    return cli


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    # Every family in the inventory takes part: sysctl is core Linux -- procps on
    # Ubuntu/RedHat and busybox on Alpine all speak ``-w``, ``-p`` and
    # ``--system`` -- so nothing is filtered out by family here. An inventory
    # with no host is a valid no-op.
    if any(
        entry["connection"].get("connector", "ssh") != "ssh" for entry in inventory
    ):
        raise ValueError("use persistent SSH hosts for the sysctl examples")
    return inventory


# The escalation tool per OS family: every request writes a root-owned file
# under ``/etc`` and re-loads the kernel, so it must elevate. A stock Alpine
# image ships no ``sudo`` -- only a passwordless ``doas`` -- so the sudo-only
# spelling is not portable across the three families the examples target.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` combines ``sudo``, ``su`` and ``doas`` in the fixed order doas then
    sudo then su, so exactly one is ever set here; an unknown family falls back
    to ``sudo``. The run-as user and any password stay in the inventory.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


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
