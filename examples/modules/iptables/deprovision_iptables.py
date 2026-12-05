# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision iptables/ipset on the demo hosts after the iptables examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_iptables.py``. That helper asks each family's package manager for
``("iptables", "ipset")``; the teardown reverses the same transaction with
``present=False`` (``purge=True`` on apt)::

    sudo apt-get purge -y iptables ipset   # Ubuntu
    sudo dnf -y remove ipset               # RedHat (iptables kept, see below)

One family-scoped difference, following the base-image rule of the sweep
contract: on Enterprise Linux the ``iptables`` RPM belongs to the image -- the
AlmaLinux install-time evidence shows ``ipset`` arriving with the sweep while
``iptables`` predates it, so on a converged host the provisioner's ``iptables``
half was itself a fact-gated no-op. Removing it would be a change provisioning
never made (and would drag ``nftables``-adjacent dependents), so the RedHat
request names only ``ipset``. The Ubuntu half keeps the full pair. Neither
family's ruleset state needs a step: ``iptables``/``ipset`` rules live in the
kernel, and the examples flush what they add.

The module is runnable on its own::

    uv run python examples/modules/iptables/deprovision_iptables.py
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
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_iptables import IPTABLES_PACKAGES

# The one name the RedHat teardown removes: the ``iptables`` RPM of the install
# set is base-image-owned on Enterprise Linux (see the module docstring), so it
# stays; ``ipset`` is what the provisioner actually adds there.
REDHAT_REMOVED_PACKAGES = ("ipset",)


def remove_iptables_apt(host: Host) -> Generator[OperationRequest]:
    """Purge both debs (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove iptables and ipset",
        packages=IPTABLES_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_ipset_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the ipset RPM, keeping the image-owned iptables package."""
    yield op(
        dnf.packages,
        name="Remove ipset",
        packages=REDHAT_REMOVED_PACKAGES,
        present=False,
        sudo=True,
    )


# Each family's teardown deploy, keyed exactly like provision_iptables' table:
# Ubuntu and RedHat only, no Alpine entry.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_iptables_apt,
    "RedHat": remove_ipset_dnf,
}


async def deprovision_iptables(inventory: list[dict[str, Any]]) -> None:
    """Remove the sweep-installed iptables packages on supported hosts.

    The mirror of ``provision_iptables``: group by ``family``, ``run`` that
    family's removal deploy, leave unknown families alone. Same error contract:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing transaction.
    """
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

    print(f"== Deprovisioning iptables on: {', '.join(hosts)} ==")
    try:
        await deprovision_iptables(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== iptables teardown done (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
