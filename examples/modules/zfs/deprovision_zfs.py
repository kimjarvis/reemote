# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision OpenZFS (and the ``tank`` pool) after the zfs examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_zfs.py``, walking its steps back in the opposite order::

    zpool destroy -f tank                     # only if the pool is online
    modprobe -r zfs                           # only if the module is loaded
    losetup -d <loop>; rm -f /var/tmp/reemote-zfs.img
    sudo apt-get purge -y zfsutils-linux                       # Ubuntu
    sudo dnf -y remove zfs zfs-release epel-release            # RedHat

Everything except the package removals rides one guarded elevated ``Shell``
action, because none of it has an operation counterpart -- and every half must
tolerate a host where provisioning never ran or a reboot already dissolved the
state. The pool itself is destroyed, not exported: ``zpool create`` is the
action being reversed, so leaving the pool metadata in the backing image would
not return the host below it, and destroy also takes every dataset the sibling
examples made under ``tank/``. The destroy is guarded on ``zpool`` existing
*and* answering for ``tank`` (after a reboot the pool simply is not imported),
the module unload on ``zfs`` appearing in ``/proc/modules`` (``modprobe -r``
of an unloaded module errors), the loop detach on ``losetup -j`` rows for the
backing image, and the image delete on the file existing -- a never-
provisioned host walks the guards and exits 0 having changed nothing.

Then the packages, keyed by family like the installs they reverse: Ubuntu
purges ``zfsutils-linux``; RedHat removes the union of the ``zfs`` meta, the
``zfs-release`` RPM whose repository pointed at it (the transaction's erase
takes ``/etc/yum.repos.d/zfs.repo`` with it) and ``epel-release`` -- the
repository step installed that first, and every other directory that needs
EPEL installs it at its own boundary, so removing it here cannot strand a
later sweep. A fact-gated re-run after teardown plans nothing anywhere. Alpine
is never contacted: capability-blocked in provisioning, skipped here too. A
RedHat host the capability probe set aside is walked all the same, because every
half above is guarded -- where nothing was installed the guards simply find
nothing to undo.

The module is runnable on its own::

    uv run python examples/modules/zfs/deprovision_zfs.py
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
    Shell,
    apt,
    dnf,
    gather_action,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_zfs import (
    POOL_IMAGE,
    REDHAT_ZFS_PACKAGES,
    UBUNTU_ZFS_PACKAGES,
)

# The release RPM the repo step installed by URL, and the EPEL release it ran
# first: both are named so the removal transaction erases their repository
# files along with the packages (zfs writes neither into /etc/dnf/modules.d).
REDHAT_REMOVED_PACKAGES = (*REDHAT_ZFS_PACKAGES, "zfs-release", "epel-release")

# The pool-side reversal as one guarded action (see the docstring): destroy the
# online pool, unload the module, detach every loop attachment of the backing
# image, drop the image. ``set -e`` so a real failure surfaces instead of
# hiding behind the trailing guards; each half first tests that it applies.
POOL_TEARDOWN_COMMAND = (
    "sh -c 'set -e; "
    "if command -v zpool >/dev/null 2>&1 && zpool list tank >/dev/null 2>&1; "
    "then zpool destroy -f tank; fi; "
    "if grep -qw zfs /proc/modules; then modprobe -r zfs; fi; "
    f'for L in $(losetup -j {POOL_IMAGE} | cut -d: -f1); do losetup -d "$L"; done; '
    f"if [ -f {POOL_IMAGE} ]; then rm -f {POOL_IMAGE}; fi'"
)


def remove_zfs_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the userland deb the install named."""
    yield op(
        apt.packages,
        name="Remove zfsutils-linux",
        packages=UBUNTU_ZFS_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_zfs_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the meta, its release RPM and EPEL in one transaction."""
    yield op(
        dnf.packages,
        name="Remove zfs, zfs-release and epel-release",
        packages=REDHAT_REMOVED_PACKAGES,
        present=False,
        sudo=True,
    )


# Family package teardowns mirroring PROVISIONERS' key set; the pool teardown
# runs across both families as one shell barrier before them.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_zfs_apt,
    "RedHat": remove_zfs_dnf,
}


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check its exit."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, f"sudo {command}", result["exit_status"], result["stderr"])


async def deprovision_zfs(inventory: list[dict[str, Any]]) -> None:
    """Tear the ``tank`` pool and OpenZFS back down on Ubuntu and RedHat.

    The mirror of ``provision_zfs`` in reverse: pool/module/storage first
    (those steps need the tools still installed), then each family's package
    removal. Same error contract as the provisioner; other families are never
    contacted.
    """
    eligible = [entry for entry in inventory if entry.get("family") in DEPROVISIONERS]
    if not eligible:
        return

    await _run_shell(eligible, POOL_TEARDOWN_COMMAND)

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

    print(f"== Deprovisioning zfs on: {', '.join(hosts)} ==")
    try:
        await deprovision_zfs(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== zfs removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
