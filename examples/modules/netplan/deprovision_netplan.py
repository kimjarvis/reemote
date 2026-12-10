# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision netplan after the netplan directory's examples.

This is a *usage* example, not part of the library. The directory ensures netplan
through ``provision_netplan.py`` -- the ``netplan.io`` deb on Ubuntu, which ships it
as its default network generator, and the EPEL ``netplan`` RPM on Enterprise Linux,
which does not carry it in any base repository::

    sudo dnf -y remove netplan   # RedHat only (what provision_netplan installed)

Only the Enterprise Linux install is a provisioning *delta*, so only it is taken
back off. Ubuntu's ``netplan.io`` is base-image-owned -- the host came with it and
the whole network stack depends on it -- so purging it would strip distro tooling
rather than restore the pre-sweep state, and the Ubuntu deploy is deliberately empty.
``epel-release`` is kept too: it is a shared repository package other examples in the
fleet install from, not this directory's payload. The managed drop-ins the examples
write (``/etc/netplan/99-reemote-*.yaml``) are already removed by the examples
themselves -- each is self-restoring -- so there is no file to delete here.

One barrier, fact-gated so a host without the RPM (the Ubuntu family, or a re-run
after teardown) sends nothing: ``dnf.packages`` with ``present=False`` removes
``netplan`` through the host's own manager. netplan owns no long-running unit of its
own -- it is a generator, not a daemon -- so there is no service to stop first.

The module is runnable on its own::

    uv run python examples/modules/netplan/deprovision_netplan.py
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
    dnf,
    op,
    run,
    validate_inventory,
)

# The RPM provision_netplan installs on Enterprise Linux, removed again here. A
# module-level tuple so the request kwargs stay hashable and identical across the
# prepare and apply phases.
REDHAT_NETPLAN_PACKAGES = ("netplan",)


def uninstall_netplan_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove the EPEL ``netplan`` RPM (fact-gated on the installed-packages fact)."""
    yield op(
        dnf.packages,
        name="Remove netplan",
        packages=REDHAT_NETPLAN_PACKAGES,
        present=False,
        sudo=True,
    )


# Family teardown deploys. Ubuntu is absent: its ``netplan.io`` is a base-image
# package the examples only asserted was present, never installed, so there is
# nothing to remove; Alpine never installed anything.
PACKAGE_REMOVERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": uninstall_netplan_redhat,
}


async def deprovision_netplan(inventory: list[dict[str, Any]]) -> None:
    """Take the netplan RPM back off the Enterprise Linux hosts.

    Same error contract as the directory's examples:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing package transaction.
    """
    for family, deploy in PACKAGE_REMOVERS.items():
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
        if entry.get("family") in PACKAGE_REMOVERS
    ]
    if not hosts:
        print("\n== No RedHat host carries a netplan install to remove; nothing to deprovision ==")
        return

    print(f"== Deprovisioning netplan on: {', '.join(hosts)} ==")
    try:
        await deprovision_netplan(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== netplan removed (RedHat hosts back to their pre-sweep state) ==")


if __name__ == "__main__":
    asyncio.run(main())
