# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision Node.js/npm on the demo hosts after the npm examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_npm.py`` and reverses exactly the actions that helper performs::

    sudo apt-get purge -y nodejs npm   # Ubuntu
    sudo dnf -y remove nodejs npm      # RedHat

``provision_npm`` installs the runtime for both families and, on Ubuntu only,
follows up with the separate ``npm`` deb when the probe finds no client. The
teardown needs no mirror of that probe: the removal set is the *union* of both
install sets, and asking to remove a name the host never had is a fact-gated
no-op on the installed-packages fact. One request per family, ``present=False``
(``purge=True`` on apt); there is no ``"Alpine"`` entry because the npm
examples skip that family, so provisioning installed nothing there.

The module is runnable on its own::

    uv run python examples/modules/npm/deprovision_npm.py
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
from provision_npm import (
    REDHAT_NPM_PACKAGES,
    UBUNTU_NPM_CLIENT_PACKAGES,
    UBUNTU_NPM_PACKAGES,
)

# Union of everything the Ubuntu branches can install: the runtime always, the
# separate client deb only on builds that lack it -- removing a name the host
# never had is a fact-gated no-op, so no probe is needed here.
UBUNTU_REMOVED_PACKAGES = UBUNTU_NPM_PACKAGES + UBUNTU_NPM_CLIENT_PACKAGES


def remove_npm_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the nodejs (and any npm) debs (one fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove nodejs and npm",
        packages=UBUNTU_REMOVED_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_npm_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the nodejs/npm RPMs (one fact-gated request)."""
    yield op(
        dnf.packages,
        name="Remove nodejs and npm",
        packages=REDHAT_NPM_PACKAGES,
        present=False,
        sudo=True,
    )


# Each family's teardown deploy, keyed exactly like provision_npm's table: no
# Alpine entry, because the provisioner has none either.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_npm_apt,
    "RedHat": remove_npm_dnf,
}


async def deprovision_npm(inventory: list[dict[str, Any]]) -> None:
    """Remove Node.js and npm on every supported inventory host.

    The mirror of ``provision_npm``: group by ``family``, ``run`` that family's
    removal deploy, leave unknown families alone. Same error contract:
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

    print(f"== Deprovisioning npm on: {', '.join(hosts)} ==")
    try:
        await deprovision_npm(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== npm removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
