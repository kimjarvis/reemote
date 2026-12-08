# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision podman on the demo hosts after the buildx examples have run.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_podman.py``: it reverses exactly the actions that helper performs,
returning a host to the state it had before provisioning. The live sweep calls
it once per host after every script in ``examples/modules/buildx/`` has
finished; no buildx example imports or awaits it.

Deprovisioning is the reemote equivalent of::

    sudo apt-get purge -y podman                # Ubuntu
    sudo dnf -y remove podman                   # RedHat
    sudo rm -rf /var/lib/containers             # runtime storage the RPM leaves

Each family's deploy yields one ``*.packages`` request with ``present=False``
(``purge=True`` on apt, so the package's config tree goes with it), idempotent
on the same installed-packages fact the installer rode: a host that never
carried podman plans no change and sends nothing. The image- and volume storage
under ``/var/lib/containers`` is not RPM payload -- ``podman`` creates it on its
first pull -- so one guarded elevated ``Shell`` action removes it afterwards;
the ``[ -d ]`` test keeps the step a no-op where the directory was never made. A
package purge leaves the overlay ``merged`` and ``shm`` mounts of a build that
was still attached when podman went away, and ``rm -rf`` then dies with
``Device or resource busy``; the action therefore lazily detaches every mount
under the directory, deepest-first, before deleting it. Buildx itself needs no
step: it is a plugin directory the package owns and the transaction removes.

The module is runnable on its own::

    uv run python examples/modules/buildx/deprovision_podman.py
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
from provision_podman import PODMAN_PACKAGES

# The runtime storage podman creates on its first pull; not package payload, so
# package removal leaves it behind. The cleanup test guards on its existence. A
# purge does not unmount a still-attached build's overlay ``merged`` and ``shm``
# mounts, so a bare ``rm -rf`` fails with "Device or resource busy"; the step
# first lazily (``umount -l``) detaches every mount rooted under the directory,
# deepest-first so children go before their parent, and only then removes it.
# ``findmnt``/``grep`` no-ops when nothing is mounted, so the whole thing is
# still a plain directory removal on a host that never ran a build.
STORAGE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/containers ]; then"
    " findmnt -rno TARGET | grep \"^/var/lib/containers/\""
    " | sort -r | xargs -r -n1 umount -l 2>/dev/null || true;"
    " rm -rf /var/lib/containers; fi'"
)


def remove_podman_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the podman deb with ``apt.packages``.

    One branch-free request, ``present=False`` and ``purge=True`` so the config
    tree goes with the binary; idempotent on ``AptPackages``. Elevated: the
    dpkg database is root-owned.
    """
    yield op(
        apt.packages,
        name="Remove podman",
        packages=PODMAN_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_podman_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the podman RPM with ``dnf.packages``.

    The RedHat mirror of the apt step: ``present=False`` renders
    ``dnf -y remove podman``, idempotent on the installed-packages fact, and
    ``sudo=True`` writes the root-owned rpm database.
    """
    yield op(
        dnf.packages,
        name="Remove podman",
        packages=PODMAN_PACKAGES,
        present=False,
        sudo=True,
    )


# Each family's teardown deploy; the same two families provision_podman knows.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_podman_apt,
    "RedHat": remove_podman_dnf,
}


async def _clean_storage(entries: list[dict[str, Any]]) -> None:
    """Fan the guarded storage-directory removal out over ``entries``."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=STORAGE_CLEANUP_COMMAND, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, STORAGE_CLEANUP_COMMAND, result["exit_status"], result["stderr"])


async def deprovision_podman(inventory: list[dict[str, Any]]) -> None:
    """Remove podman and its runtime storage on every supported inventory host.

    The mirror of ``provision_podman``: group by ``family``, ``run`` that
    family's removal deploy, then the elevated storage cleanup; an entry of an
    unknown family is left alone. Same error contract -- unreachable hosts and
    rejected escalations raise ``HostConnectionError`` / ``PrivilegeError``, a
    failing transaction or shell raises ``CommandError`` naming the host.
    """
    removed: list[dict[str, Any]] = []
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await run(entries, deploy)
        removed.extend(entries)
    if removed:
        await _clean_storage(removed)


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

    print(f"== Deprovisioning podman on: {', '.join(hosts)} ==")
    try:
        await deprovision_podman(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== podman removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
