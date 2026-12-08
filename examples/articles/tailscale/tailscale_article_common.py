# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading and preview/apply for the tailscale article.

Every script selects the Ubuntu and RedHat entries of the inventory: both install
the ``tailscale`` package from their own manager and run ``tailscaled`` under a
systemd unit, so both families build the same tailnet, while Alpine is excluded
for want of systemd. See ``SUPPORTED_FAMILIES`` for the full rationale.
"""

import argparse
import json
from pathlib import Path

from reemote import apt, dnf, format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# The families the examples run on. Both install ``tailscale`` from their own
# repository (apt on Ubuntu, dnf on RedHat, adding the vendor repo when the base
# sources do not carry it), and both drive the ``tailscaled`` daemon and the
# ``wg-quick@`` interface through systemd units. ``Alpine`` is left out because it
# boots OpenRC rather than systemd, so ``systemd.service`` and
# ``wireguard.manage_service`` have no unit manager to reconcile there -- a
# genuine capability boundary, not a missing package.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The paths the article's examples manage. Tailscale is installed as an ordinary
# ``tailscale`` package whose daemon unit is ``tailscaled.service``; the subnet
# router persists its forwarding through a numbered ``sysctl.d`` drop-in, and the
# raw WireGuard interface lives as ``wg0.conf`` beside its ``wg0.key``.
TAILSCALE_PACKAGE = "tailscale"
TAILSCALED_UNIT = "tailscaled"
SYSCTL_DROPIN = "/etc/sysctl.d/99-tailscale.conf"
WG_INTERFACE = "wg0"
WG_KEY_DIR = "/etc/wireguard"
WG_CONFIG = f"{WG_KEY_DIR}/{WG_INTERFACE}.conf"


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts")
    return cli


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [
        entry for entry in inventory if entry["family"] in SUPPORTED_FAMILIES
    ]
    # An inventory with no supported host is a valid no-op.
    if any(
        entry["connection"].get("connector", "ssh") != "ssh" for entry in selected
    ):
        raise ValueError("use persistent SSH hosts for the tailscale examples")
    return selected


def is_ubuntu_or_redhat(host):
    """Run a family-neutral request on either supported family, never on Alpine."""
    return host.family in SUPPORTED_FAMILIES


def package_manager(host):
    """The family's own package operation, so one request name installs on both.

    ``apt.packages`` on Ubuntu and ``dnf.packages`` on RedHat both take the same
    ``packages`` tuple and both are idempotent on their installed-packages fact,
    which keeps the plan's request names identical across the fleet.
    """
    return apt.packages if host.family == "Ubuntu" else dnf.packages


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
    print(format_log(report))
    return report
