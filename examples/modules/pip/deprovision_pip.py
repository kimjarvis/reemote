# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the pip example venv after the pip examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_pip.py``, reversing what that helper actually changes on a demo
host::

    sudo apt-get purge -y python3-venv       # Ubuntu only
    sh -c 'rm -rf /tmp/reemote-pip-example-venv'   # unprivileged, all families

Two of the provisioner's three package names are base-image-owned and follow
the KEEP rule of the sweep contract: the AlmaLinux install-time evidence puts
``python3-pip-wheel`` at the image build (so ``provision_pip`` added nothing on
RedHat), and the Alpine step names ``python3`` itself -- removing the core
interpreter would break the host that every other example logs into. Only
Ubuntu's ``python3-venv`` deb is a real provisioning addition, so it is the
only package removal, one fact-gated ``apt.packages`` request with
``present=False`` and ``purge=True``.

The venv the helper created is the other half: ``VENV_PATH`` lives under /tmp
and was built *unprivileged*, so the teardown removes it the same way -- one
guarded, unprivileged ``Shell`` action over every supported family, a no-op on
a host where the directory was never made.

The module is runnable on its own::

    uv run python examples/modules/pip/deprovision_pip.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    apt,
    gather_action,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pip import UBUNTU_VENV_PACKAGES, VENV_CREATE_COMMAND, VENV_PATH

# Families provision_pip knows; RedHat and Alpine get the venv cleanup only,
# their wheel package being base-image-owned (see the module docstring).
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The unprivileged mirror of VENV_CREATE_COMMAND, guarded on the directory
# existing so a host that never provisioned answers exit 0 having changed
# nothing. The venv belongs to the SSH user, so no escalation.
VENV_CLEANUP_COMMAND = (
    f"sh -c 'if [ -d {VENV_PATH} ]; then rm -rf {VENV_PATH}; fi'"
)


def remove_python3_venv_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the python3-venv deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove python3-venv",
        packages=UBUNTU_VENV_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


async def _clean_venv(entries: list[dict[str, Any]]) -> None:
    """Fan the unprivileged venv-directory removal out over ``entries``."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=VENV_CLEANUP_COMMAND)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, VENV_CLEANUP_COMMAND, result["exit_status"], result["stderr"])


async def deprovision_pip(inventory: list[dict[str, Any]]) -> None:
    """Remove the venv everywhere and Ubuntu's python3-venv deb.

    The mirror of ``provision_pip``'s two barriers in reverse: the unprivileged
    venv cleanup first (its interpreter stays), then the family's package
    removal. Unknown families are never contacted. Same error contract:
    ``HostConnectionError`` / ``PrivilegeError`` for transport failures,
    ``CommandError`` naming the host for a failing transaction or shell.
    """
    supported = [entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES]
    if supported:
        await _clean_venv(supported)

    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if ubuntu:
        await run(ubuntu, remove_python3_venv_apt)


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
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning pip example venv on: {', '.join(hosts)} ==")
    print(f"   (mirror of: {VENV_CREATE_COMMAND})")
    try:
        await deprovision_pip(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== pip venv removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
