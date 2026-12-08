# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the LXD snap on the demo hosts after the lxd examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_lxd.py``, walking its three barriers back in the opposite order::

    sudo sh -c 'gpasswd -d "$SUDO_USER" lxd'     # the group grant
    sudo snap remove lxd                        # both families' install
    sudo systemctl disable --now snapd snapd.socket   # RedHat bring-up
    sudo rm /snap /usr/sbin/lxc /usr/sbin/lxd         # RedHat side effects
    sudo dnf -y remove snapd epel-release             # RedHat packages

Provisioning ran: RedHat EPEL/snapd install and enable/symlink/wrapper bring-up,
then the ``lxd`` snap on both families, then ``lxd init --auto`` and the
``lxd``-group grant. The teardown starts with the group un-grant -- same
elevated ``sh -c`` carrier as the grant so ``$SUDO_USER`` resolves to the same
login user, but with ``gpasswd -d`` as the verb -- because the group itself
disappears with the snap and editing membership afterwards is meaningless.
One ``snap.package`` request with ``present=False`` then removes the snap; the
initialized daemon's whole state (pool, profile, ``lxdbr0``) lives under
``/var/snap/lxd`` and is the snap's own payload, so the removal is also the
``lxd init`` reversal. Only then does RedHat tear its snapd back down: the
deploy stops and disables the two units, the guarded cleanup action deletes
the ``/snap`` symlink and the ``lxc``/``lxd`` PATH wrappers the bring-up wrote,
and the final ``dnf.packages`` request removes the client and ``epel-release``.
Ubuntu keeps its base-image snapd; Alpine is never contacted (no
``LXD_FAMILIES`` entry there either).

The module is runnable on its own::

    uv run python examples/modules/lxd/deprovision_lxd.py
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
    dnf,
    gather_action,
    op,
    run,
    snap,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_lxd import EPEL_PACKAGES, LXD_PACKAGES, SNAPD_PACKAGES

# The reversal of provision_lxd's GROUP_COMMAND: same elevated ``sh -c`` carrier
# so ``$SUDO_USER`` resolves to the same login user. The command is
# ``gpasswd -d`` rather than ``usermod -rG`` -- the form
# ``examples/modules/incus/deprovision_incus.py`` and ``examples/roles/docker.py``
# already use -- because shadow-utils only grew ``-r`` after 4.8.1: Ubuntu
# 22.04's ``usermod`` answers ``invalid option -- 'r'`` and exits 2, the same
# usage failure that is indistinguishable from "not a member". The guard is a
# membership test rather than a bare ``getent group lxd``: the reversal must
# answer exit 0 whenever there is nothing to undo -- ``$SUDO_USER`` empty (a
# direct root session), the ``lxd`` group already gone with a snap removed out
# from under this teardown, or the login user never added. ``id -nG`` lists the
# user's groups, so ``grep -qw lxd`` runs the un-grant only when the membership
# genuinely exists.
GROUP_UNSET_COMMAND = (
    "sh -c 'if [ -n \"$SUDO_USER\" ] && id -nG \"$SUDO_USER\" 2>/dev/null"
    " | grep -qw lxd; then gpasswd -d \"$SUDO_USER\" lxd; fi'"
)

# The RedHat bring-up's hand-made side effects, each guarded on existing: the
# /snap symlink and the two PATH wrappers. Not package payload, so the RPM
# removal leaves them; this action follows it.
SNAP_SIDE_EFFECTS_CLEANUP_COMMAND = (
    "sh -c 'if [ -L /snap ]; then rm /snap; fi; "
    "for binary in lxc lxd; do if [ -x \"/usr/sbin/$binary\" ]; then "
    "rm -f \"/usr/sbin/$binary\"; fi; done'"
)


def remove_lxd_snap(host: Host) -> Generator[OperationRequest]:
    """Remove the lxd snap (fact-gated on SnapPackage)."""
    yield op(
        snap.package,
        name="Remove lxd",
        packages=LXD_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_snapd_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: stop+disable the units, then remove client and EPEL release."""
    yield op(
        systemd.service,
        name="Stop and disable snapd.socket",
        service="snapd.socket",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Stop and disable snapd",
        service="snapd",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Remove snapd and epel-release",
        packages=SNAPD_PACKAGES + EPEL_PACKAGES,
        present=False,
        sudo=True,
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, f"sudo {command}", result["exit_status"], result["stderr"])


async def deprovision_lxd(inventory: list[dict[str, Any]]) -> None:
    """Tear the LXD stack back down on the Ubuntu and RedHat hosts.

    The mirror of ``provision_lxd`` in reverse: un-grant the group, remove the
    snap on both families, then the RedHat snapd reversal (units, packages,
    then the guarded side-effect action). Other families are never contacted.
    Same error contract: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a
    failing removal or shell.
    """
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    targets = ubuntu + redhat
    if not targets:
        return

    # 1. Both families: hand the login user back out of the daemon group while
    #    the group still exists.
    await _run_shell(targets, GROUP_UNSET_COMMAND)

    # 2. Both families: the snap itself, daemon state included.
    await run(targets, remove_lxd_snap)

    # 3. RedHat only: snapd units and packages, then the wrapper/symlink sweep.
    if redhat:
        await run(redhat, remove_snapd_dnf)
        await _run_shell(redhat, SNAP_SIDE_EFFECTS_CLEANUP_COMMAND)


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
        if entry.get("family") in ("Ubuntu", "RedHat")
    ]
    if not hosts:
        print("\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning lxd on: {', '.join(hosts)} ==")
    try:
        await deprovision_lxd(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== lxd removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
