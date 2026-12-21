# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading and preview/apply for the systemd_networkd article.

Every script selects the Ubuntu and RedHat entries of the inventory: the article
writes ``.network``/``.netdev``/``.link`` files under ``/etc/systemd/network`` and
reconciles the ``systemd-networkd.service`` unit, both of which ship with systemd
on each family, while Alpine is excluded because it runs OpenRC and has no
networkd to drive.

The two rows that name ``networkctl`` ask for one more thing: the CLI itself. The
unit *files* are readable everywhere the daemon is, but ``networkctl`` is not part
of every Enterprise Linux install, and a row that shells out to it would then die
on *command not found* (exit 127) instead of reporting a host the daemon is not
configured through. ``has_networkctl`` is the guard those rows carry, and
``capture_networkctl`` is the probe that fills it: one cheap presence read per row,
announced in its output, so the absent CLI is a named skip rather than a failure.
"""

import argparse
import asyncio
import json
from pathlib import Path

from reemote import (
    Host,
    Which,
    format_log,
    format_plan,
    gather_fact,
    run,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# The families the lab runs on: both carry ``systemd-networkd`` as part of
# systemd and manage it through the same units, so the article's requests are
# family-neutral. ``Alpine`` boots OpenRC rather than systemd, so there is no
# networkd daemon for ``systemd.service`` or ``networkctl`` to reconcile -- a
# genuine capability boundary, not a missing package.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The directory ``systemd_networkd`` manages, and every bare unit filename the
# article writes. ``network_unit`` takes the bare name and always writes under
# this directory, so ``NetworkdUnits`` (keyed by basename) and the removal loop
# in the cleanup script name exactly this set. The numeric prefixes only order
# the sidebar-style reading of the directory; networkd applies *every* matching
# file, so the names also keep each example's ``[Match]`` on its own device.
NETWORK_DIR = "/etc/systemd/network"
STATIC_UNIT = "60-reemote-eth1.network"
LAB_UNITS = ("60-reemote-lab0.network", "60-reemote-lab1.network")
DHCP_UNITS = ("60-reemote-dhcp-eth2.network", "90-reemote-lan99.link")
BOND_UNITS = (
    "61-reemote-rmbond0.netdev",
    "61-reemote-rmvlan110.netdev",
    "61-reemote-rmbr0.netdev",
    "62-reemote-eth3.network",
    "62-reemote-eth4.network",
    "63-reemote-rmbond0.network",
    "63-reemote-rmvlan110.network",
    "63-reemote-rmbr0.network",
)
MANAGED_UNITS = (STATIC_UNIT, *LAB_UNITS, *DHCP_UNITS, *BOND_UNITS)
MANAGED_PATHS = tuple(f"{NETWORK_DIR}/{name}" for name in MANAGED_UNITS)

# Which hosts carry the ``networkctl`` CLI, filled by ``capture_networkctl`` ahead of
# any plan that guards on it. The read is host-keyed and deliberately closed over by
# the predicate below, because a ``when`` guard must be a stable module-level name --
# the same one the preview and the apply of one row resolve to.
NETWORKCTL: dict[str, bool] = {}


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
        raise ValueError("use persistent SSH hosts for the systemd_networkd examples")
    return selected


def is_ubuntu_or_redhat(host):
    """Run a family-neutral request on either supported family, never on Alpine."""
    return host.family in SUPPORTED_FAMILIES


def has_networkctl(host):
    """Whether the probe found ``networkctl`` on this host.

    ``is True`` rather than a plain truthiness test: a host the probe never reached,
    or one that dropped out of the snapshot, is treated as lacking the CLI, so its
    requests skip instead of failing the batch on a 127.
    """
    return NETWORKCTL.get(host.name) is True


async def capture_networkctl(hosts):
    """Record which of ``hosts`` carry ``networkctl``, and name the ones that do not.

    The presence read is ``command -v networkctl`` (``Which``), which needs no
    elevation and never fails, so this pass costs one round trip per host and turns
    the missing-CLI case into a reported skip. Callers that already own their hosts
    (the read-only row) pass them in; ``execute`` opens and closes its own.
    """
    if not hosts:
        return {}
    found = await gather_fact(hosts, Which, "networkctl")
    NETWORKCTL.update({name: bool(path) for name, path in found.items()})
    missing = sorted(name for name, path in found.items() if not path)
    if missing:
        print("== Skipped (no networkctl): " + ", ".join(missing) + " ==")
    return dict(NETWORKCTL)


async def execute(inventory, deploy, *, apply_changes, probe=False):
    """Preview the deploy, then apply it only when asked.

    ``probe`` is passed by the row whose every request names ``networkctl``, and it
    runs ahead of the preview rather than only under ``--apply``: the preview is the
    phase that reads ``NetworkdLinks`` over SSH, so on a host without the CLI that
    read-only pass is what fails -- with exit 127 rather than a plan.
    """
    if not inventory:
        print("No Ubuntu or RedHat hosts in the inventory; nothing to do.")
        return None
    if probe:
        hosts = [Host.from_inventory(entry) for entry in inventory]
        try:
            await capture_networkctl(hosts)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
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
