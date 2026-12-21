# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading, provisioning, escalation and preview/apply.

Every script in this directory manages one of the three tables the article owns,
so the shared names live here: the article can list them, ``nftables_inspect.py``
can check them and ``nftables_cleanup.py`` can remove them without any of the
three importing a second copy of the inventory.

The guard is a family test rather than a distribution test. ``nft`` needs the
``nf_tables`` kernel module, which the demo Ubuntu and RedHat hosts both carry and
the demo Alpine host's ``virt`` kernel does not, so the two families are what the
examples accept and everything else in the inventory is skipped rather than
failing. Both supported families escalate with ``sudo``, so the requests can name
one flag.

Having the kernel support is not the same as having the binary: ``nft`` comes from
the ``nftables`` package, which one of the demo RedHat hosts was handed without.
``provision`` therefore runs before the first fact read, exactly as an upstream role
opens with a package task.
"""

import argparse
import json
from pathlib import Path
from typing import Any

from reemote import apt, dnf, format_log, format_plan, op, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# The inet tables the article creates: ``reemote_lab`` is what the targeted
# operations converge, ``reemote_atomic`` is what the whole-file load owns. A
# dedicated name per route is what keeps the two examples from unloading each
# other's rules, and keeps ``flush ruleset`` out of every request.
LAB_TABLE = "reemote_lab"
ATOMIC_TABLE = "reemote_atomic"
# The ip-family table the atomic example adds for the source-NAT half of an edge
# firewall. It needs its own family because ``nat`` hooks do not exist in inet.
NAT_TABLE = "reemote_nat"
# Where the rendered ruleset document is installed. ``/etc/nftables`` exists on the
# RedHat host and not on the Ubuntu one, and ``files.install`` mkdir -p's the
# parent as part of its elevated install, so one path serves both families.
RULESET_PATH = "/etc/nftables/reemote-lab.nft"
# The packaged boot-time entry points, named so the article can warn about them:
# ``nftables.service`` runs ``nft -f`` on exactly one of these, and the Ubuntu copy
# begins with ``flush ruleset``.
UBUNTU_ENTRY_POINT = "/etc/nftables.conf"
REDHAT_ENTRY_POINT = "/etc/sysconfig/nftables.conf"

# Families whose demo kernel can load ``nf_tables``. See the module docstring.
FIREWALL_FAMILIES = ("Ubuntu", "RedHat")
# The ownership comment prefix every rule this article writes carries. It is what
# lets a changed rule be replaced instead of duplicated, and what lets a foreign
# rule with the same text be left alone.
OWNERSHIP = "reemote"


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts")
    return cli


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [entry for entry in inventory if entry["family"] in FIREWALL_FAMILIES]
    # An inventory with no supported host is a valid no-op.
    if any(
        entry["connection"].get("connector", "ssh") != "ssh" for entry in selected
    ):
        raise ValueError("use persistent SSH hosts for the nftables examples")
    return selected


def is_nftables_host(host):
    return host.family in FIREWALL_FAMILIES


def owned(name):
    """The ownership comment one managed object carries."""
    return f"{OWNERSHIP}:{name}"


# The package owning ``nft``, under the two package managers the supported families
# ship. The name is identical on both; a host that already has it plans no change.
NFTABLES_PACKAGES = ("nftables",)


def install_package(host):
    """Provision ``nft`` with the family's own package manager."""
    module = apt if host.family == "Ubuntu" else dnf
    yield op(
        module.packages,
        name="Install nftables",
        packages=NFTABLES_PACKAGES,
        sudo=True,
    )


async def provision(inventory: list[dict[str, Any]]):
    """Make sure every supported host has the ``nft`` binary before reading it.

    Runs one package deploy per family group, selected from static ``family`` data,
    so no host is contacted by a package manager it does not have. It applies rather
    than plans: the fact reads that follow -- even in a preview -- need the tool.
    """
    for family in FIREWALL_FAMILIES:
        entries = [entry for entry in inventory if entry["family"] == family]
        if entries:
            await run(entries, install_package)


async def execute(inventory, deploy, *, apply_changes):
    if not inventory:
        print("No nftables hosts in the inventory; nothing to do.")
        return None
    await provision(inventory)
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
