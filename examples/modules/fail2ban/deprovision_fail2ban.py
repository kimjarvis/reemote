# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision fail2ban on the demo hosts after the fail2ban examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_fail2ban.py``, reversing its four kinds of change::

    sudo systemctl disable --now fail2ban     # the unit bring-up
    sudo rm /etc/fail2ban/jail.d/reemote-demo.conf   # the seeded jail fragment
    sudo apt-get purge -y fail2ban            # Ubuntu install
    sudo dnf remove -y --setopt=clean_requirements_on_remove=False \
        fail2ban fail2ban-firewalld           # RedHat install

Order mirrors the install's dependency chain in reverse. The server must be
running to have been talked to, but nothing needs it once the jail fragment
goes, so the teardown stops and disables the unit first (one
``systemd.service`` request, ``running=False``/``enabled=False``, fact-gated on
the unit state), then removes the suite's own ``jail.d`` fragment -- the file
``files.install`` seeded, taken back with a ``files.file`` request with
``present=False`` so only *this* config piece goes, not the package-owned tree
beside it -- and finally the packages, per family: the Ubuntu purge and the
union of the two Enterprise Linux RPMs the provisioner installed in one
transaction (``fail2ban`` and its ``fail2ban-firewalld`` action). The EL request
pins that transaction to the two RPMs with
``extra_uninstall_args="--setopt=clean_requirements_on_remove=False"``: dnf's
default additionally erases dependencies it pulled in that nothing wants any
more, and a single failing scriptlet in such a dragged-in package -- the
``ipset`` ``PREUN`` on CentOS Stream 9 -- aborts the whole removal, leaving
fail2ban installed and the rest of the teardown unrun. An orphaned dependency is
the safer residue, the same reasoning the ``iptables`` directory applies to the
netfilter tooling its teardown leaves behind. A host that
never provisioned plans no change on every step, bans and all: the kernel-side
ban state dies with the server anyway. No repository was ever added, so none
needs removing. Alpine has no entry, as in the provisioner's table.

The module is runnable on its own::

    uv run python examples/modules/fail2ban/deprovision_fail2ban.py
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apt,
    dnf,
    files,
    op,
    run,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_fail2ban import (
    EL_PACKAGES,
    FAIL2BAN_PACKAGES,
    JAIL_PATH,
    SERVICE_NAME,
)


def stop_fail2ban(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the unit the bring-up started (fact-gated)."""
    yield op(
        systemd.service,
        name="Stop and disable fail2ban",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        sudo=True,
    )


def remove_jail_fragment(host: Host) -> Generator[OperationRequest]:
    """Delete the suite's own jail.d fragment, leaving the package tree alone."""
    yield op(
        files.file,
        name="Remove the sshd jail fragment",
        path=JAIL_PATH,
        present=False,
        sudo=True,
    )


def remove_fail2ban_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the deb (fact-gated on AptPackages)."""
    yield op(
        apt.packages,
        name="Remove fail2ban",
        packages=FAIL2BAN_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_fail2ban_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove both RPMs the one install transaction added.

    ``clean_requirements_on_remove=False`` keeps the transaction to those two
    RPMs. Left at its default, dnf also erases the dependencies it dragged in --
    ``ipset`` among them -- and one failing scriptlet in a package the suite
    never named aborts the removal outright, so fail2ban stays installed and the
    steps after it never run. An orphaned dependency left installed is the
    cheaper outcome.
    """
    yield op(
        dnf.packages,
        name="Remove fail2ban and fail2ban-firewalld",
        packages=EL_PACKAGES,
        present=False,
        extra_uninstall_args="--setopt=clean_requirements_on_remove=False",
        sudo=True,
    )


# Family package teardowns, keyed like provision_fail2ban's table; the service
# stop and fragment removal are family-independent barriers run over both.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_fail2ban_apt,
    "RedHat": remove_fail2ban_dnf,
}


async def deprovision_fail2ban(inventory: list[dict[str, Any]]) -> None:
    """Tear fail2ban back down on every supported inventory host.

    The mirror of ``provision_fail2ban`` in reverse: stop the unit, remove the
    seeded fragment, then each family's package removal. Unknown families are
    never contacted. Same error contract: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing transaction or file write.
    """
    supported = [entry for entry in inventory if entry.get("family") in DEPROVISIONERS]
    if not supported:
        return

    await run(supported, stop_fail2ban)
    await run(supported, remove_jail_fragment)

    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in DEPROVISIONERS
    ]
    if not hosts:
        print("\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning fail2ban on: {', '.join(hosts)} ==")
    try:
        await deprovision_fail2ban(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== fail2ban removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
