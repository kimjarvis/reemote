# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision GnuPG on the demo hosts after the gpg examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_gpg.py``, and documents a base-image exception rather than a real
teardown: every demo image already ships GnuPG -- the AlmaLinux install-time
evidence shows the ``gnupg2`` RPM dated to the image build, not to the sweep --
so on a converged host ``provision_gpg`` planned no change at all. Removing the
package would therefore be a change provisioning never made, and would drag
core dependents (``dnf`` itself, ``ssh``'s key handling on some images).

That is what the :data:`REMOVE_BASE_TOOLS` flag encodes. While it is ``False``
(the shipped default) the deprovision table is empty and the script contacts
no host: a documented no-op, honest about the provisioner having installed
nothing. Flip it to ``True`` only on a host whose image genuinely lacks GnuPG,
and the three family deploys below run the mirror removals::

    sudo apt-get purge -y gnupg    # Ubuntu
    sudo dnf -y remove gnupg2      # RedHat
    doas apk delete gnupg          # Alpine

Each is one ``*.packages`` request with ``present=False``, fact-gated on the
same installed-packages fact the installer rode.

The module is runnable on its own::

    uv run python examples/modules/gpg/deprovision_gpg.py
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
from provision_gpg import (
    ALPINE_GPG_PACKAGES,
    REDHAT_GPG_PACKAGES,
    UBUNTU_GPG_PACKAGES,
)

# The gnupg pair belongs to the base-image KEEP list of the sweep contract:
# every demo image ships it, so provisioning added nothing to remove. Set to
# True only to force the removal on a host that starts without GnuPG.
REMOVE_BASE_TOOLS = False


def remove_gnupg_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the gnupg deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove gnupg",
        packages=UBUNTU_GPG_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_gnupg_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the gnupg2 RPM (one branch-free, fact-gated request)."""
    yield op(
        dnf.packages,
        name="Remove gnupg2",
        packages=REDHAT_GPG_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_gnupg_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the gnupg apk; ``doas`` because Alpine has no ``sudo``."""
    yield op(
        apk.packages,
        name="Remove gnupg",
        packages=ALPINE_GPG_PACKAGES,
        present=False,
        doas=True,
    )


# Empty unless the base-image exception above is lifted, which is what makes
# ``main`` skip every host by default.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = (
    {
        "Ubuntu": remove_gnupg_apt,
        "RedHat": remove_gnupg_dnf,
        "Alpine": remove_gnupg_apk,
    }
    if REMOVE_BASE_TOOLS
    else {}
)


async def deprovision_gpg(inventory: list[dict[str, Any]]) -> None:
    """Remove GnuPG on every supported inventory host, if the flag allows it.

    The mirror of ``provision_gpg``: group by ``family``, ``run`` that family's
    removal deploy, leave unknown families alone. With the default flag no
    family is listed, so nothing is contacted.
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
            "\n== gnupg is base-image-owned (REMOVE_BASE_TOOLS is False); "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning gnupg on: {', '.join(hosts)} ==")
    try:
        await deprovision_gpg(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== gnupg removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
