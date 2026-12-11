# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision OpenZFS (and the ``tank`` pool) after the zfs examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_zfs.py``, walking its steps back in the opposite order::

    zpool destroy -f tank                     # only if the pool is online
    losetup -d <loop>; rm -f /var/tmp/reemote-zfs.img
    modprobe -r zfs || report held            # only if the module is loaded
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
the loop detach on ``losetup -j`` rows for the backing image, the image delete on
the file existing, and the module unload on ``zfs`` appearing in
``/proc/modules`` (``modprobe -r`` of an unloaded module errors) -- a never-
provisioned host walks the guards and exits 0 having changed nothing.

The unload is deliberately the *last* step and the only non-fatal one, and that
ordering is the whole point. Under ``set -e`` a step that fails takes the rest of
the chain with it, and OpenZFS is entitled to fail ``modprobe -r`` on a host that
has nothing left to hold: destroy the last pool and the module can keep a baseline
reference for as long as its own ``z_taskq`` threads exist, which no wait drains
and no dependency the sweep created explains. Unloading first would therefore let
a benign refusal hide the two things the sweep really allocated -- the loop
attachment and its 256 MiB root-owned backing file. Releasing those first and
demoting the unload to *reported* is what keeps ``set -e`` useful for the
destructive half (an abandoned live pool is a genuine failure) without turning a
retained module into a leak: the action prints ``MODULE HELD refcnt=<n>`` and
:func:`deprovision_zfs` returns those hosts so ``main`` reports them, exiting 0.
A module the kernel would not release is not sweep state, and saying so is the
honest signal.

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
# online pool, release the storage the sweep allocated, then try the module
# unload. ``set -e`` so a real failure surfaces instead of hiding behind the
# trailing guards; each half first tests that it applies, and only the unload is
# allowed to fail -- it reports itself as ``MODULE HELD`` instead.
POOL_TEARDOWN_COMMAND = (
    "sh -c 'set -e; "
    "if command -v zpool >/dev/null 2>&1 && zpool list tank >/dev/null 2>&1; "
    "then zpool destroy -f tank; fi; "
    f'for L in $(losetup -j {POOL_IMAGE} | cut -d: -f1); do losetup -d "$L"; done; '
    f"if [ -f {POOL_IMAGE} ]; then rm -f {POOL_IMAGE}; fi; "
    "if grep -qw zfs /proc/modules; then modprobe -r zfs || "
    'echo "MODULE HELD refcnt=$(cat /sys/module/zfs/refcnt 2>/dev/null)"; fi\''
)


# What the guarded pool teardown prints for a host whose module the kernel would
# not release, and what :func:`_held_hosts` looks for in its stdout.
HELD_MARKER = "MODULE HELD"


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


async def _run_shell(entries: list[dict[str, Any]], command: str) -> dict[str, dict]:
    """Fan one elevated ``Shell`` command out over ``entries``, check it, return it.

    The exit status is the only thing a caller has to have right -- a non-zero
    result is raised as a ``CommandError`` naming the host -- but the teardown also
    reads what the command *printed*, so the raw per-host results come back rather
    than nothing.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, f"sudo {command}", result["exit_status"], result["stderr"])
    return results


def _held_hosts(results: dict[str, dict]) -> dict[str, str]:
    """Map each host that refused the unload to the reference it reported.

    A host whose ``modprobe -r zfs`` printed :data:`HELD_MARKER` still has the
    module loaded -- with no pool, no dataset and no mount left, which is OpenZFS
    holding its own taskq reference rather than state this sweep allocated. That
    is reported, not failed: the value carries the refcount the action read so the
    banner can name it.
    """
    held: dict[str, str] = {}
    for name, result in results.items():
        for line in (result["stdout"] or "").splitlines():
            if line.startswith(HELD_MARKER):
                held[name] = line.removeprefix(HELD_MARKER).strip() or "refcnt unknown"
    return held


async def deprovision_zfs(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """Tear the ``tank`` pool and OpenZFS back down on Ubuntu and RedHat.

    The mirror of ``provision_zfs`` in reverse: pool/storage first (those steps
    need the tools still installed), then each family's package removal. Same
    error contract as the provisioner; other families are never contacted. Returns
    the hosts whose module the kernel kept, so ``main`` can say so.
    """
    eligible = [entry for entry in inventory if entry.get("family") in DEPROVISIONERS]
    if not eligible:
        return {}

    pool_results = await _run_shell(eligible, POOL_TEARDOWN_COMMAND)
    held = _held_hosts(pool_results)

    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
    return held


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
        held = await deprovision_zfs(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if held:
        detail = ", ".join(f"{name} ({refcnt})" for name, refcnt in sorted(held.items()))
        print(f"== Held (zfs module retained, no pools left): {detail} ==")

    print("== zfs removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
