# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision podman on the demo hosts after the podman examples have run.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_podman_runtime.py``: it reverses exactly the actions that helper
performs, returning a host to the state it had before provisioning. The live
sweep calls it once per host after every script in ``examples/modules/podman/``
has finished; no podman example imports or awaits it.

Deprovisioning is the reemote equivalent of::

    sudo sh -c 'rm -f /srv/reemote-build/Containerfile /srv/reemote-compose/compose.yaml;
                rmdir /srv/reemote-build /srv/reemote-compose /srv; true'  # only when left empty
    sudo apt-get purge -y podman                # Ubuntu
    sudo dnf -y remove podman                   # RedHat
    doas apk del podman                         # Alpine (which ships no sudo)
    sudo rm -rf /var/lib/containers             # runtime storage the packages leave
    sudo sh -c 'grep -qw overlay /proc/modules && modprobe -r overlay || true'  # the module the provisioner loaded

Each family's deploy yields one ``*.packages`` request with ``present=False``
(``purge=True`` on apt, so the package's config tree goes with it), idempotent
on the same installed-packages fact the installer rode: a host that never
carried podman plans no change and sends nothing. The unseed runs *first* and
mirrors the seeding step's privilege exactly -- elevated, because the seeding
wrote root-owned files under the root-owned ``/srv`` -- but guarded: it removes
exactly the two files the provisioner writes and ``rmdir``s the trees only when
they are left empty, so a directory an operator owned before provisioning
survives untouched. The image- and
volume storage under ``/var/lib/containers`` is not package payload -- podman
creates it on its first pull -- so one guarded elevated ``Shell`` action removes
it afterwards; the ``[ -d ]`` test keeps the step a no-op where the directory
was never made. A package purge leaves a still-attached container's overlay
``merged`` and ``shm`` mounts behind, so the action lazily detaches every mount
under the directory, deepest-first, before deleting it; without that a bare
``rm -rf`` would fail with ``Device or resource busy``.

Finally the ``overlay`` kernel module the provisioner loaded (issue #131) is
unloaded, reversed last so nothing still mounted depends on it: the step is
guarded on ``overlay`` actually being a loaded module rather than built into
the kernel (``modprobe -r`` of an unloaded or built-in module errors), and
``|| true`` lets a refusal for a busy module -- one another workload on the
shared demo host still has mounted -- pass without failing the teardown, since
this script has no claim on that other workload's mounts.

The module is runnable on its own::

    uv run python examples/modules/podman/deprovision_podman_runtime.py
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
    apk,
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
from provision_podman_runtime import _ESCALATED_FAMILIES, PODMAN_PACKAGES

# The unseed of the two demo contexts, mirroring the seeding step's privilege:
# elevated, because the provisioner wrote root-owned files under the root-owned
# ``/srv``, and carried by its own ``sh -c`` so the whole compound command lands
# inside one escalation. It removes exactly the files the provisioner wrote,
# then rmdir's the trees (and /srv itself) only when they are left empty --
# rmdir cannot remove a non-empty directory, so an operator's own build or
# Compose project survives. The trailing ``true`` keeps the step a no-op when a
# path was never created.
CONTEXT_CLEANUP_COMMAND = (
    "sh -c 'rm -f /srv/reemote-build/Containerfile /srv/reemote-compose/compose.yaml; "
    "rmdir /srv/reemote-build /srv/reemote-compose /srv 2>/dev/null; true'"
)

# The runtime storage podman creates on its first pull; not package payload, so
# package removal leaves it behind. The cleanup test guards on its existence. A
# purge does not unmount a still-attached container's overlay ``merged`` and
# ``shm`` mounts, so a bare ``rm -rf`` fails with "Device or resource busy"; the
# step first lazily (``umount -l``) detaches every mount rooted under the
# directory, deepest-first, and only then removes it.
STORAGE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/containers ]; then"
    " findmnt -rno TARGET | grep \"^/var/lib/containers/\""
    " | sort -r | xargs -r -n1 umount -l 2>/dev/null || true;"
    " rm -rf /var/lib/containers; fi'"
)

# The reversal of the provisioner's overlay-module load (issue #131). Guarded
# on ``overlay`` being a *loaded module* rather than built into the kernel --
# ``/proc/modules`` only ever lists the former, and ``modprobe -r`` of a
# built-in or already-unloaded module errors. ``|| true`` keeps a refusal for a
# busy module (another workload on the shared demo host still has an overlay
# mount up) from failing the whole teardown: this script never touches that
# other workload's mounts, so it has no claim on unloading what backs them.
MODPROBE_REMOVE_OVERLAY_COMMAND = (
    "sh -c 'if grep -qw overlay /proc/modules; then modprobe -r overlay || true; fi'"
)


def remove_podman_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the podman deb with ``apt.packages`` (Ubuntu).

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
    """Remove the podman RPM with ``dnf.packages`` (RedHat).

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


def remove_podman_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the podman apk with ``apk.packages`` (Alpine, no ``sudo``).

    ``present=False`` renders ``apk del podman``; the request is flagged
    ``doas=True`` because the demo Alpine host escalates through passwordless
    ``doas``. Idempotent on the installed-packages fact.
    """
    yield op(
        apk.packages,
        name="Remove podman",
        packages=PODMAN_PACKAGES,
        present=False,
        doas=True,
    )


# Each family's teardown deploy; the same three families provision_podman_runtime
# knows.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_podman_apt,
    "RedHat": remove_podman_dnf,
    "Alpine": remove_podman_apk,
}


async def _run_shell(
    entries: list[dict[str, Any]], command: str, *, doas: bool
) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    Every step is elevated, mirroring the seeding: the context unseed removes
    root-owned files under ``/srv``, the storage cleanup removes
    ``/var/lib/containers``, and the overlay-module unload talks to the kernel.
    Each command carries its own ``sh -c`` so the whole compound body lands
    inside one escalation; ``doas`` selects the Alpine escalator and ``sudo``
    the Ubuntu/RedHat one.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts,
            Shell,
            command=command,
            sudo=not doas,
            doas=doas,
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def deprovision_podman(inventory: list[dict[str, Any]]) -> None:
    """Remove podman, its seeded contexts and its runtime storage per family.

    The mirror of ``provision_podman_runtime.provision_podman``: group by
    ``family``, unseed the contexts, ``run`` that family's removal deploy, then
    the storage cleanup, then unload the overlay module the provisioner loaded
    -- every shell step elevated the way its provisioning twin was; an entry of
    an unknown family is left alone. Same error contract -- unreachable hosts and
    rejected escalations raise ``HostConnectionError`` / ``PrivilegeError``, a
    failing transaction or shell raises ``CommandError`` naming the host.
    """
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        doas = _ESCALATED_FAMILIES[family] == "doas"
        await _run_shell(entries, CONTEXT_CLEANUP_COMMAND, doas=doas)
        await run(entries, deploy)
        await _run_shell(entries, STORAGE_CLEANUP_COMMAND, doas=doas)
        await _run_shell(entries, MODPROBE_REMOVE_OVERLAY_COMMAND, doas=doas)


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

    print(f"== Deprovisioning podman on: {', '.join(hosts)} ==")
    try:
        await deprovision_podman(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== podman removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
