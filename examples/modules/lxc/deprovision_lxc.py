# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision classic LXC on the demo hosts after the lxc examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_lxc.py``, walking its four barriers back in the opposite order::

    sudo lxc-destroy -f web-01                          # the fixture pass
    sudo systemctl disable --now lxc-net                # the bridge pass
    sudo apt-get purge -y lxc lxc-templates             # Ubuntu install
    sudo dnf -y remove lxc lxc-templates dnsmasq epel-release   # RedHat

Provisioning went: packages -> ``lxc-net`` unit -> probe-gated bridge script ->
``web-01`` fixture, because a container cannot start into a bridge that does not
exist. The teardown reverses the dependency chain: the fixture is destroyed
first (``lxc.container`` with ``present=False``, reading ``LxcContainers`` the
same way the creator did, so a host without ``web-01`` sends nothing; the
downloaded rootfs under ``/var/lib/lxc`` goes with it), then the bridge unit is
stopped and disabled (``systemd.service`` ``running=False``/``enabled=False`` --
the unit's own ExecStop takes ``lxcbr0`` down with it), then the packages come
out per family: the Ubuntu pair purge, and on RedHat the union of the install
set and the EPEL release that made it resolvable (the bridge script left no
file to clean; it is the package's own payload). The Alpine host is never
contacted, exactly as in provisioning -- it has no ``LXC_FAMILIES`` entry.

The module is runnable on its own::

    uv run python examples/modules/lxc/deprovision_lxc.py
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
    lxc,
    op,
    run,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_lxc import (
    BRIDGE_UNIT,
    EPEL_PACKAGES,
    FIXTURE_CONTAINER,
    REDHAT_PACKAGES,
    UBUNTU_PACKAGES,
)


def destroy_fixture(host: Host) -> Generator[OperationRequest]:
    """Destroy the demo container (fact-gated on LxcContainers)."""
    yield op(
        lxc.container,
        name=f"Destroy {FIXTURE_CONTAINER}",
        container_name=FIXTURE_CONTAINER,
        present=False,
        sudo=True,
    )


def stop_bridge(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the ``lxc-net`` unit the bridge pass started."""
    yield op(
        systemd.service,
        name="Stop the LXC bridge",
        service=BRIDGE_UNIT,
        running=False,
        enabled=False,
        sudo=True,
    )


def remove_lxc_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the liblxc and template debs."""
    yield op(
        apt.packages,
        name="Remove classic LXC",
        packages=UBUNTU_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_lxc_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the install union, EPEL release included.

    One request naming the three RPMs of ``REDHAT_PACKAGES`` plus the
    ``epel-release`` package the deploy put in front of them; removing a name
    the host never had is a fact-gated no-op.
    """
    yield op(
        dnf.packages,
        name="Remove classic LXC and EPEL",
        packages=REDHAT_PACKAGES + EPEL_PACKAGES,
        present=False,
        sudo=True,
    )


# Family package teardowns, keyed like provision_lxc's table.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_lxc_apt,
    "RedHat": remove_lxc_dnf,
}


async def deprovision_lxc(inventory: list[dict[str, Any]]) -> None:
    """Tear the LXC stack back down on every supported inventory host.

    The mirror of ``provision_lxc`` in reverse: fixture destroy, bridge stop,
    then each family's package removal. Unknown families are never contacted.
    Same error contract: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a
    failing destroy, unit change or transaction.
    """
    supported = [entry for entry in inventory if entry.get("family") in DEPROVISIONERS]
    if supported:
        await run(supported, destroy_fixture)
        await run(supported, stop_bridge)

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

    print(f"== Deprovisioning lxc on: {', '.join(hosts)} ==")
    try:
        await deprovision_lxc(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== lxc removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
