# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision logrotate on the demo hosts after the logrotate examples have run.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_logrotate.py``: it reverses exactly the actions that helper
performs, returning a host to the state it had before provisioning. The live
sweep calls it once per host after every script in
``examples/modules/logrotate/`` has finished; no logrotate example imports or
awaits it.

Deprovisioning is the reemote equivalent of::

    sudo apt-get purge -y logrotate    # Ubuntu
    sudo dnf -y remove logrotate       # RedHat
    doas apk del logrotate             # Alpine (which ships no sudo)

Each family's deploy yields one ``*.packages`` request with ``present=False``
(``purge=True`` on apt, so the package's config tree goes with it), idempotent
on the same installed-packages fact the installer rode: a host that never
carried logrotate plans no change and sends nothing. What the examples wrote
outside the package -- the ``/etc/logrotate.d/myapp`` drop-in, any rotated
archives and the state file -- is deliberately *not* removed: the drop-in is
the rule operation's own artifact rather than a provisioning seed, and
``logrotate.rule`` already carries its own removal path, so the boundary
teardown only reverses what ``provision_logrotate`` did.

The module is runnable on its own::

    uv run python examples/modules/logrotate/deprovision_logrotate.py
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
from provision_logrotate import LOGROTATE_PACKAGES


def remove_logrotate_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the logrotate deb with ``apt.packages`` (Ubuntu).

    One branch-free request, ``present=False`` and ``purge=True`` so the config
    tree goes with the binary; idempotent on ``AptPackages``. Elevated: the
    dpkg database is root-owned.
    """
    yield op(
        apt.packages,
        name="Remove logrotate",
        packages=LOGROTATE_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_logrotate_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the logrotate RPM with ``dnf.packages`` (RedHat).

    The RedHat mirror of the apt step: ``present=False`` renders
    ``dnf -y remove logrotate``, idempotent on the installed-packages fact, and
    ``sudo=True`` writes the root-owned rpm database.
    """
    yield op(
        dnf.packages,
        name="Remove logrotate",
        packages=LOGROTATE_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_logrotate_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the logrotate apk with ``apk.packages`` (Alpine, no ``sudo``).

    ``present=False`` renders ``apk del logrotate``; the request is flagged
    ``doas=True`` because the demo Alpine host escalates through passwordless
    ``doas``. Idempotent on the installed-packages fact.
    """
    yield op(
        apk.packages,
        name="Remove logrotate",
        packages=LOGROTATE_PACKAGES,
        present=False,
        doas=True,
    )


# Each family's teardown deploy; the same three families provision_logrotate
# knows.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_logrotate_apt,
    "RedHat": remove_logrotate_dnf,
    "Alpine": remove_logrotate_apk,
}


async def deprovision_logrotate(inventory: list[dict[str, Any]]) -> None:
    """Remove logrotate per family, the mirror of ``provision_logrotate``.

    Group by ``family``, then ``run`` that family's removal deploy; an entry of
    an unknown family is left alone. Same error contract -- unreachable hosts
    and rejected escalations raise ``HostConnectionError`` /
    ``PrivilegeError``, a failing transaction raises ``CommandError`` naming
    the host.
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

    print(f"== Deprovisioning logrotate on: {', '.join(hosts)} ==")
    try:
        await deprovision_logrotate(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== logrotate removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
