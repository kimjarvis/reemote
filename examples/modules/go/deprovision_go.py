# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the Go toolchain on the demo hosts after the go examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_go.py`` and reverses exactly the actions that helper performs::

    sudo apt-get purge -y golang-go   # Ubuntu
    sudo dnf -y remove golang         # RedHat
    doas apk delete go                # Alpine

``provision_go`` yields one fact-gated install request per family and nothing
else -- no units, no repos, no shell side-effects -- so the teardown is the
same single request with ``present=False`` (``purge=True`` on apt, so the
deb's config tree goes with it). A host that never gained the package plans no
change, which keeps the script safe to re-run. GOPATH-style build trees live in
the login user's home and belong to the examples' own ``go build`` runs, not to
provisioning; they stay untouched.

The module is runnable on its own::

    uv run python examples/modules/go/deprovision_go.py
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
    apk,
    apt,
    dnf,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_go import (
    ALPINE_GO_PACKAGES,
    REDHAT_GO_PACKAGES,
    UBUNTU_GO_PACKAGES,
)


def remove_golang_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the golang-go deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove golang-go",
        packages=UBUNTU_GO_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_golang_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the golang RPM (one branch-free, fact-gated request)."""
    yield op(
        dnf.packages,
        name="Remove golang",
        packages=REDHAT_GO_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_golang_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the go apk.

    Flagged ``doas=True``: the Alpine host has no ``sudo`` and its
    ``/etc/doas.conf`` allows the passwordless ``apk delete``.
    """
    yield op(
        apk.packages,
        name="Remove go",
        packages=ALPINE_GO_PACKAGES,
        present=False,
        doas=True,
    )


# Each family's teardown deploy, keyed exactly like provision_go's table.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_golang_apt,
    "RedHat": remove_golang_dnf,
    "Alpine": remove_golang_apk,
}


async def deprovision_go(inventory: list[dict[str, Any]]) -> None:
    """Remove the Go toolchain on every supported inventory host.

    The mirror of ``provision_go``: group by ``family``, ``run`` that family's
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
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning go on: {', '.join(hosts)} ==")
    try:
        await deprovision_go(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== go removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
