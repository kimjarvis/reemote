# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the RubyGems toolchain on the demo hosts after the gem examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_gem.py`` and reverses exactly the actions that helper performs::

    sudo apt-get purge -y ruby-rubygems   # Ubuntu
    sudo dnf -y remove rubygems           # RedHat
    doas apk delete ruby                  # Alpine

Each family's deploy yields one ``*.packages`` request with ``present=False``,
fact-gated on the same installed-packages fact the installer rode, so a host
that never gained the package (or kept it from its image) plans no change. The
Alpine half removes the ``ruby`` apk itself -- the interpreter provision_gem
installed for the ``gem`` command; on a family whose image shipped ruby, the
transaction removes what the image shipped too, which is why the sweep runs
this only inside the gem directory, whose examples re-provision on the next
visit. Gems the examples installed into the system gem tree disappear with the
package's own payload directories; user-scoped ``--install-dir`` trees belong to
the examples, not to provisioning, and stay untouched.

The module is runnable on its own::

    uv run python examples/modules/gem/deprovision_gem.py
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
from provision_gem import (
    ALPINE_GEM_PACKAGES,
    REDHAT_GEM_PACKAGES,
    UBUNTU_GEM_PACKAGES,
)


def remove_rubygems_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the ruby-rubygems deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove ruby-rubygems",
        packages=UBUNTU_GEM_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_rubygems_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the rubygems RPM (one branch-free, fact-gated request)."""
    yield op(
        dnf.packages,
        name="Remove rubygems",
        packages=REDHAT_GEM_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_rubygems_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the ruby apk that carries Alpine's ``gem`` command.

    Flagged ``doas=True``: the Alpine host has no ``sudo`` and its
    ``/etc/doas.conf`` allows the passwordless ``apk delete``.
    """
    yield op(
        apk.packages,
        name="Remove ruby",
        packages=ALPINE_GEM_PACKAGES,
        present=False,
        doas=True,
    )


# Each family's teardown deploy, keyed exactly like provision_gem's table.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_rubygems_apt,
    "RedHat": remove_rubygems_dnf,
    "Alpine": remove_rubygems_apk,
}


async def deprovision_gem(inventory: list[dict[str, Any]]) -> None:
    """Remove the RubyGems packages on every supported inventory host.

    The mirror of ``provision_gem``: group by ``family``, ``run`` that family's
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

    print(f"== Deprovisioning gem on: {', '.join(hosts)} ==")
    try:
        await deprovision_gem(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== rubygems removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
