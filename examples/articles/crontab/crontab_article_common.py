# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, cron provisioning and preview/apply plumbing for the crontab article examples.

This helper loads and validates the multi-family inventory, exposes
``privilege_kwargs`` (sudo on Ubuntu/RedHat, doas on the sudo-less Alpine host)
and ``parse_apply_flag``, and provides ``provision_cron`` plus ``execute``.
Provisioning runs one package deploy per family (Debian ``cron``, Enterprise
Linux ``cronie``, Alpine ``busybox``) before any example reads or writes, and
``execute`` prints the plan, returns None on preview, and applies only when
``--apply`` is given.
"""

import argparse
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    ApplyReport,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    dnf,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
Deploy = Callable[[Host], Generator[OperationRequest]]

# Every family the article runs on, in the order its hosts are reported.
FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: the root-owned staging and system-file
# requests need root, but a stock Alpine image ships no sudo at all -- only a
# passwordless doas -- so the sudo-only spelling that works on Ubuntu and
# RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The package that owns the ``crontab`` command for each family: Debian's
# ``cron`` on Ubuntu, ``cronie`` on Enterprise Linux, and the BusyBox applets
# on Alpine, where ``crontab`` and ``crond`` are built into ``busybox``.
CRON_PACKAGES = {"Ubuntu": ("cron",), "RedHat": ("cronie",), "Alpine": ("busybox",)}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def _load_inventory() -> list[dict]:
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    # Every family takes part -- nothing is filtered out by family here.
    # An empty inventory is a valid no-op.
    return inventory


INVENTORY = _load_inventory()


def install_cron_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Ensure Debian's ``cron`` package, which owns ``/usr/bin/crontab``.

    The request is flagged ``sudo=True`` because the install writes APT state
    under root; the package fact behind ``apt.packages`` makes a host that
    already has it plan nothing.
    """
    yield op(
        apt.packages,
        name="Install cron",
        packages=CRON_PACKAGES["Ubuntu"],
        sudo=True,
    )


def install_cron_redhat(host: Host) -> Generator[OperationRequest]:
    """Ensure ``cronie``, the Enterprise Linux provider of ``crontab``.

    Same shape as the Ubuntu deploy with ``dnf.packages`` and ``sudo=True``:
    the install is gated on the ``DnfPackages`` fact, so an AlmaLinux or CentOS
    Stream host that already ships cronie (both do) is a no-op.
    """
    yield op(
        dnf.packages,
        name="Install cronie",
        packages=CRON_PACKAGES["RedHat"],
        sudo=True,
    )


def install_cron_alpine(host: Host) -> Generator[OperationRequest]:
    """Ensure BusyBox, the Alpine provider of ``crontab`` and ``crond``.

    Alpine has no separate cron package to name: the applets live in
    ``busybox``, which every Alpine image installs, so this request converges
    immediately. It is flagged ``doas=True`` because the host's only escalation
    tool is doas; the sudo-spelled request would exit 127 there.
    """
    yield op(
        apk.packages,
        name="Install busybox",
        packages=CRON_PACKAGES["Alpine"],
        doas=True,
    )


# The provisioning deploys, one per inventory family. Grouping the inventory by
# ``entry["family"]`` before each ``run`` is what lets these requests carry no
# ``when`` guard and no family test -- a host is never addressed by a package
# manager it does not have, and an unknown family is not contacted at all.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_cron_ubuntu,
    "RedHat": install_cron_redhat,
    "Alpine": install_cron_alpine,
}


async def provision_cron(inventory: list[dict]) -> None:
    """Install each family's cron provider before any example reads or writes.

    The shared prerequisite every article script awaits ahead of its own
    deploy: one ``run`` per family group, driven from :data:`PROVISIONERS`. It
    is a pure helper -- it prints nothing and returns nothing, and each ``run``
    owns and closes its own hosts. A host that already provides ``crontab``
    plans no change, so the step is safe to repeat.

    An unreachable host or a rejected escalation raises ``HostConnectionError``
    or ``PrivilegeError``; a failing package transaction raises ``CommandError``
    naming the host and the command.
    """
    for family in FAMILIES:
        deploy = PROVISIONERS[family]
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


def parse_apply_flag(description: str, argv: list[str] | None = None) -> bool:
    """Parse the explicit opt-in to mutating the real inventory hosts."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="apply the previewed changes (default: preview only)",
    )
    return parser.parse_args(argv).apply


async def execute(deploy: Deploy, *, apply_changes: bool) -> ApplyReport | None:
    """Provision and preview over SSH, then apply only when explicitly requested."""
    try:
        print("== Inventory (Ubuntu, RedHat and Alpine hosts) ==")
        print(", ".join(f"{entry['host']} ({entry['family']})" for entry in INVENTORY))

        if not INVENTORY:
            print("\nEmpty inventory; nothing to do.")
            return None

        hosts = [
            entry["host"]
            for entry in INVENTORY
            if entry.get("family") in PROVISIONERS
        ]
        print(f"\n== Provisioning cron on: {', '.join(hosts)} ==")
        await provision_cron(INVENTORY)

        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("\n== Plan (prepare phase, read-only) ==")
        print(format_plan(plans))
        assert report is None

        if not apply_changes:
            print("\nPreview only; pass --apply to change the host.")
            return None

        _plans, report, _hosts = await run(INVENTORY, deploy)
        print("\n== Applied ==")
        assert report is not None
        print(format_log(report, show_commands=True))
        return report
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
