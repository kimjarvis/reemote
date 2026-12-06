# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the ``networkctl`` client on the Enterprise Linux demo hosts.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_systemd_networkd.py``. That helper asks ``dnf`` for
``("systemd-networkd",)``; the teardown reverses the same transaction with
``present=False``::

    sudo dnf -y remove systemd-networkd     # RedHat

Only the RedHat family has an entry: the package is not what puts
``networkctl`` on Ubuntu (it ships inside ``systemd`` there, and removing a
part of the init system is not a teardown step anyone wants), and the Alpine
host never had a networkd to begin with. So neither is contacted.

Nothing else needs a step. The helper never enabled or started
``systemd-networkd.service`` -- the RPM's own preset leaves it ``disabled`` and
``inactive`` -- so there is no daemon to stop and no unit state to unwind. The
examples write their unit files under ``/etc/systemd/network`` and remove them
themselves; anything left there is a package file that ``dnf remove`` owns and
drops with the package.

The module is runnable on its own::

    uv run python examples/modules/systemd_networkd/deprovision_systemd_networkd.py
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

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd_networkd import NETWORKD_PACKAGES


def remove_networkd_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the ``systemd-networkd`` RPM with ``dnf.packages``.

    Idempotent the same way the install is: the removal is gated on the
    installed-packages fact, so a host that never had the package (or has
    already been cleaned) plans no change. ``sudo=True`` because the
    transaction writes the root-owned rpm database.
    """
    yield op(
        dnf.packages,
        name="Remove systemd-networkd",
        packages=NETWORKD_PACKAGES,
        present=False,
        sudo=True,
    )


# Each family's teardown deploy, keyed exactly like provision_systemd_networkd's
# table: RedHat only, since that is the only family the helper installs on.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": remove_networkd_dnf,
}


async def deprovision_systemd_networkd(inventory: list[dict[str, Any]]) -> None:
    """Remove the sweep-installed networkd client on supported hosts.

    The mirror of ``provision_systemd_networkd``: group by ``family``, ``run``
    that family's removal deploy, leave other families alone. Same error
    contract: ``HostConnectionError`` / ``PrivilegeError`` for transport and
    escalation failures, ``CommandError`` naming the host for a failing
    transaction.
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
        entry["host"] for entry in inventory if entry.get("family") in DEPROVISIONERS
    ]
    if not hosts:
        print("\n== No 'RedHat' host in the inventory; nothing to deprovision ==")
        return

    print(f"== Deprovisioning networkctl on: {', '.join(hosts)} ==")
    try:
        await deprovision_systemd_networkd(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== networkctl teardown done (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
