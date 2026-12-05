# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the hardware-inspection tools after the hardware examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_hardware.py``, and documents a base-image exception rather than a
real teardown: ``util-linux`` and ``procps``/``procps-ng`` are image-owned on
every demo host -- the AlmaLinux install-time evidence puts both RPMs at the
image build, not the sweep -- and they are unremovable in practice anyway:
``util-linux`` carries ``mount``/``login``/``agetty`` and ``procps`` the
``ps``/``free`` the SSH stack itself leans on. On a converged host the
provisioner's request was a fact-gated no-op, so the honest teardown is one too.

That is what the :data:`REMOVE_BASE_TOOLS` flag encodes. While it is ``False``
(the shipped default) the deprovision table is empty and the script contacts no
host. Flip it to ``True`` only on a stripped host that genuinely lacks these
tools, and the family deploys run the mirror removals::

    sudo apt-get purge -y util-linux procps   # Ubuntu
    sudo dnf -y remove util-linux procps-ng   # RedHat
    doas apk delete util-linux procps         # Alpine

Each is one ``*.packages`` request with ``present=False``, fact-gated on the
same installed-packages fact the installer rode.

The module is runnable on its own::

    uv run python examples/modules/hardware/deprovision_hardware.py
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
from provision_hardware import (
    ALPINE_HARDWARE_PACKAGES,
    REDHAT_HARDWARE_PACKAGES,
    UBUNTU_HARDWARE_PACKAGES,
)

# util-linux and procps are core-image packages (see the module docstring);
# removing them drags the login/mount stack. Keep by default.
REMOVE_BASE_TOOLS = False


def remove_hardware_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the util-linux/procps debs (one fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove util-linux and procps",
        packages=UBUNTU_HARDWARE_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_hardware_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the util-linux/procps-ng RPMs (one fact-gated request)."""
    yield op(
        dnf.packages,
        name="Remove util-linux and procps-ng",
        packages=REDHAT_HARDWARE_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_hardware_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the util-linux/procps apks; ``doas`` on Alpine."""
    yield op(
        apk.packages,
        name="Remove util-linux and procps",
        packages=ALPINE_HARDWARE_PACKAGES,
        present=False,
        doas=True,
    )


# Empty unless the base-image exception above is lifted.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = (
    {
        "Ubuntu": remove_hardware_apt,
        "RedHat": remove_hardware_dnf,
        "Alpine": remove_hardware_apk,
    }
    if REMOVE_BASE_TOOLS
    else {}
)


async def deprovision_hardware(inventory: list[dict[str, Any]]) -> None:
    """Remove the hardware-inspection tools, if the flag allows it.

    The mirror of ``provision_hardware``: group by ``family``, ``run`` that
    family's removal deploy, leave unknown families alone. With the default
    flag no family is listed, so nothing is contacted.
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
            "\n== util-linux/procps are base-image-owned (REMOVE_BASE_TOOLS is "
            "False); nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning hardware tools on: {', '.join(hosts)} ==")
    try:
        await deprovision_hardware(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== hardware tools removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
