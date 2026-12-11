# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the sweep-installed netfilter packages on the demo hosts.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_iptables.py``. That helper asks each family's package manager for
``("iptables", "ipset")``; the teardown reverses the same transaction with
``present=False`` (``purge=True`` on apt), less the one name the keep rule below
excludes::

    sudo apt-get purge -y ipset    # Ubuntu
    sudo dnf -y remove ipset       # RedHat

One package-scoped difference, following the base-image rule of the sweep
contract. That rule answers a per-image question -- was this package here before
this directory ran -- rather than a per-family one, and for ``iptables`` the answer
is yes on every demo image: the AlmaLinux install-time evidence shows ``ipset``
arriving with the sweep while ``iptables`` predates it, and the Ubuntu images ship
the deb carrying the very binary this directory's examples read, so a freshly
initialised Ubuntu host answers ``/usr/sbin/iptables`` present and ``ipset``
absent -- which is also what the provisioner's own docstring records ("the Ubuntu
host lacks ``ipset``"). Provisioning's ``iptables`` half was therefore a fact-gated
no-op on both families, and purging it would leave the hosts not at but *below*
their pre-sweep state, taking away a dependency other directories never install:
podman's netavark reaches for the ``iptables`` binary when it selects the iptables
firewall driver -- 1.4.0, the Ubuntu 24.04 packaged version, does -- and a container
without it dies in network setup with ``netavark: No such file or directory``, and
the firewalld examples and ``examples/roles/firewall.py`` shell the client out
directly. Both removal tuples therefore name only ``ipset``. Neither family's
ruleset state needs a step: ``iptables``/``ipset`` rules live in the kernel, and
the examples flush what they add.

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

# The install-set name every demo image owns, so no family's teardown names it
# for removal (see the module docstring): purging the ``iptables`` deb or RPM would
# put a host below its pre-provision state and break netavark's network setup.
KEEP_PACKAGES = ("iptables",)

# What each family's teardown actually removes: the install set minus the
# image-owned name, i.e. the ``ipset`` the provisioner really adds.
REMOVED_PACKAGES = tuple(name for name in IPTABLES_PACKAGES if name not in KEEP_PACKAGES)


def remove_ipset_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the ipset deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove ipset",
        packages=REMOVED_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_ipset_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the ipset RPM, keeping the image-owned iptables package."""
    yield op(
        dnf.packages,
        name="Remove ipset",
        packages=REMOVED_PACKAGES,
        present=False,
        sudo=True,
    )


# Each family's teardown deploy, keyed exactly like provision_iptables' table:
# Ubuntu and RedHat only, no Alpine entry.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_ipset_apt,
    "RedHat": remove_ipset_dnf,
}


async def deprovision_iptables(inventory: list[dict[str, Any]]) -> None:
    """Remove the sweep-installed ipset package on supported hosts.

    The mirror of ``provision_iptables``: group by ``family``, ``run`` that
    family's removal deploy, leave unknown families alone. The two deploys
    remove the same name, because the other install-set member belongs to every
    demo image. Same error contract: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing transaction.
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

    print(
        "== ipset removed, iptables kept (image-owned; "
        "host back to its pre-provision state) =="
    )


if __name__ == "__main__":
    asyncio.run(main())
