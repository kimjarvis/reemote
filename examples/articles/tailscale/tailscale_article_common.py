# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading and preview/apply for the tailscale article.

Every script selects the Ubuntu and RedHat entries of the inventory: both can
install the ``tailscale`` package and run ``tailscaled`` under a systemd unit,
so both families build the same tailnet, while Alpine is excluded for want of
systemd. See ``SUPPORTED_FAMILIES`` for the full rationale.
"""

import argparse
import json
import sys
from pathlib import Path

from reemote import apt, dnf, format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# Rows that run a ``tailscale`` command need the CLI and its daemon on the host.
# Neither Ubuntu's archive nor the Enterprise Linux base repositories carry the
# package, so Tailscale's official install script adds its own repository and
# installs it -- and that provisioning already exists as the tailscale module
# examples' idempotent helper, so this harness imports it rather than restaging
# a second installer the article would have to keep in step.
# ``tailscale_install.py`` stays the article's own teaching row for the package
# and unit requests the helper's later passes converge.
_TAILSCALE_DIR = Path(__file__).resolve().parents[2] / "modules" / "tailscale"
if str(_TAILSCALE_DIR) not in sys.path:
    sys.path.insert(0, str(_TAILSCALE_DIR))
from provision_tailscale import provision_tailscale

# The families the examples run on. Both install ``tailscale`` through their
# own package manager (the article's teaching row adds the vendor repository
# when the base sources do not carry it, while the shared provisioner runs
# Tailscale's official install script), and both drive the ``tailscaled`` daemon
# and the ``wg-quick@`` interface through systemd units. ``Alpine`` is left out
# because it boots OpenRC rather than systemd, so ``systemd.service`` and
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


async def converge(inventory):
    """Install the client and bring its daemon up for real, ahead of any preview.

    This is the one pass a row makes without ``--apply``, and it is deliberately
    narrow: it is the module examples' own provisioner, which stages Tailscale's
    official install script with ``files.download``, runs it elevated under
    ``sudo`` only where the client is missing, and starts ``tailscaled``,
    idempotent on the staged script, the installed commands and the unit facts.
    Announcing the pass in the row's output keeps that exception visible rather
    than silent in the code.
    """
    print("== Provisioning tailscale (provision_tailscale.py) ==")
    await provision_tailscale(inventory)


async def execute(inventory, deploy, *, apply_changes, provision=False):
    """Provision the client, preview the deploy, then apply it only when asked.

    ``provision`` is passed by every row that talks to the ``tailscale`` CLI rather
    than hidden in this runner, so a reader of any single example sees the
    prerequisite it depends on. The pass runs ahead of the preview, not only under
    ``--apply``, because a preview gathers its facts over SSH first: on a host with
    no ``tailscale`` binary that read-only phase is what fails, with *command not
    found* on ``tailscale status --json`` rather than a plan. Provisioning is
    idempotent, so a host that already carries the client and its daemon sends
    nothing, and the row's own tailnet changes still stay behind ``--apply``.
    """
    if not inventory:
        print("No Ubuntu or RedHat hosts in the inventory; nothing to do.")
        return None
    if provision:
        await converge(inventory)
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
