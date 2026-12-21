# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Inventory loading, per-family Incus provisioning and preview/apply for the article.

Incus packages every family, so ``load_inventory`` keeps the whole inventory
(rejecting only non-SSH connectors) and ``FAMILIES`` lists Ubuntu/RedHat/Alpine
with a ``BECOME_METHODS`` table and ``privilege_kwargs`` for the sudo-less
Alpine host. ``ensure_incus`` awaits the shared ``provision_incus`` helper
ahead of the dry run so the fact-gathering phase has a daemon to talk to, and
``execute`` then previews/applies the deploy, mapping typed inventory, command,
connection and privilege errors to a clean exit 1.
"""

import argparse
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    run,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# The provisioning helper lives with the tool, beside the module examples rather
# than beside these scripts. Both directories go on ``sys.path`` so the imports
# below resolve whether a script is run by path (what a reader does) or imported
# by the offline example harness (what pytest does).
_HERE = Path(__file__).resolve().parent
_MODULES_DIR = _HERE.parents[1] / "modules" / "incus"
for _directory in (_HERE, _MODULES_DIR):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))
from provision_incus import provision_incus

Deploy = Callable[[Host], Generator[OperationRequest]]

# Every family the article runs on, in the order its hosts are provisioned. The
# Incus project publishes a package for all three, so no example needs a family
# guard: :func:`provision_incus` installs the daemon for whichever family a host
# belongs to and the four ``incus.ensure_*`` operations drive the same CLI
# everywhere. An unknown family is left alone by the provisioner itself.
FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: the daemon is driven over the
# ``root:incus-admin`` admin socket, so the requests need root -- but a stock
# Alpine image ships no sudo at all, only a passwordless doas. The sudo-only
# spelling that works on Ubuntu and RedHat therefore cannot elevate there.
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
    # Every family takes part -- nothing is filtered out by family here.
    # An inventory with no hosts at all is a valid no-op.
    if any(
        entry["connection"].get("connector", "ssh") != "ssh" for entry in inventory
    ):
        raise ValueError("use persistent SSH hosts for the Incus examples")
    return inventory


async def ensure_incus(inventory):
    """Converge the daemon itself with the shared provisioner, printing what it covers.

    :func:`provision_incus` is the same helper the ``examples/modules/incus``
    scripts await: it installs the family's Incus packages (the deb, the Copr
    RPM, the apk), starts the family's service, seeds a daemon the probe finds
    unseeded, grants the login user ``incus-admin`` access and gives ``root`` a
    subordinate-ID range. Every step is idempotent, so a converged host plans
    and sends nothing.

    The caller awaits it ahead of the dry run, not only ahead of the apply:
    ``run(..., dry=True)`` gathers every fact over SSH before it plans anything,
    and on a host with no ``incus`` binary that *read-only* phase is what fails,
    with a missing-command error rather than a plan.
    """
    covered = False
    for family in FAMILIES:
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if hosts:
            covered = True
            print(f"== Provisioning Incus on the {family} hosts: {', '.join(hosts)} ==")
    if not covered:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family;"
            " nothing to provision =="
        )
    await provision_incus(inventory)


async def execute(inventory, deploy, *, apply_changes, provision=True):
    """Provision the daemon, preview the deploy, then apply it only when asked.

    ``provision`` defaults to True because every Incus example needs a daemon to
    talk to; the greeting example passes ``provision=False``, since it writes two
    files and runs no ``incus`` command. Example-level changes still stay behind
    ``--apply`` -- what provisioning ahead of the preview buys is a plan that can
    be gathered at all, and it is idempotent, so a converged host is unchanged.
    """
    try:
        if not inventory:
            print("No hosts in the inventory; nothing to do.")
            return None
        if provision:
            await ensure_incus(inventory)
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
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        # The inventory file is missing, unreadable, not JSON or malformed; the
        # loader runs in the caller's ``main``, so this catches the rest.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # Provisioning reaches every host with elevated package transactions and
        # shell actions, so a failed transaction, an unreachable host or a
        # refused escalation lands here. Print the typed message -- no traceback
        # -- and exit non-zero, the contract the module examples keep.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
