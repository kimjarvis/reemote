# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision uv on the demo hosts after the uv examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_uv.py``, reversing every action that helper performs::

    sudo snap remove astral-uv              # Ubuntu and RedHat
    sudo dnf -y remove snapd epel-release   # RedHat only (bring-up reversal)
    sudo sh -c 'rm the /usr/sbin/uv wrapper and /snap symlink'   # RedHat only
    doas apk delete uv                      # Alpine

Per family, in reverse order. RedHat ran three barriers -- EPEL/snapd install,
the elevated bring-up (enable units, link ``/snap``, write the ``/usr/sbin/uv``
wrapper), then the uv snap -- so its teardown deploy first removes the snap
(``snap.package`` with ``present=False``, fact-gated on ``SnapPackage``), then
stops and disables the two units the bring-up enabled (``systemd.service``
``running=False``/``enabled=False``), then removes the ``snapd`` and
``epel-release`` RPMs in one ``dnf.packages`` request; the guarded elevated
``Shell`` action afterwards deletes the wrapper and the symlink, neither of
which is package payload. Ubuntu gets only the snap removal: its snapd is
base-image-owned (KEEP rule) and the wrapper/symlink steps never ran there.
Alpine swaps the snap for the ``uv`` apk, ``doas``-escalated like the install.

The module is runnable on its own::

    uv run python examples/modules/uv/deprovision_uv.py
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
from provision_uv import (
    EPEL_PACKAGES,
    SNAPD_PACKAGES,
    UV_PACKAGES,
    UV_SNAPS,
)

# The two hand-made side effects of the RedHat bring-up: the ``uv`` wrapper in
# /usr/sbin and the ``/snap`` symlink. Guarded on each existing, so a host that
# never ran the bring-up answers exit 0 having changed nothing.
SNAP_SIDE_EFFECTS_CLEANUP_COMMAND = (
    "sh -c 'if [ -x /usr/sbin/uv ]; then rm -f /usr/sbin/uv; fi; "
    "if [ -L /snap ]; then rm /snap; fi'"
)


def remove_uv_snap(host: Host) -> Generator[OperationRequest]:
    """Remove the astral-uv snap (Ubuntu; one fact-gated request)."""
    yield op(
        snap.package,
        name="Remove uv",
        packages=UV_SNAPS,
        present=False,
        sudo=True,
    )


def remove_uv_redhat(host: Host) -> Generator[OperationRequest]:
    """Snap, units, packages: RedHat's teardown in one ordered deploy.

    The requests run in yield order, so the snap is gone before the client
    that manages it is, and the units are down before the RPM owning them is
    removed. Everything is fact-gated and elevated; epel-release joins snapd in
    the single removal request because the provisioner installed the pair.
    """
    yield op(
        snap.package,
        name="Remove uv",
        packages=UV_SNAPS,
        present=False,
        sudo=True,
    )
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


def remove_uv_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the uv apk; ``doas`` because Alpine has no ``sudo``."""
    yield op(
        apk.packages,
        name="Remove uv",
        packages=UV_PACKAGES,
        present=False,
        doas=True,
    )


# Family deploys keyed like provision_uv's table; the RedHat entry additionally
# carries the side-effect cleanup below, so it goes through its own step.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_uv_snap,
    "Alpine": remove_uv_apk,
}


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


async def deprovision_uv(inventory: list[dict[str, Any]]) -> None:
    """Remove uv (and the RedHat snapd bring-up) on every supported host.

    The mirror of ``provision_uv``: group by ``family``, ``run`` that family's
    removal deploy, leave unknown families alone; RedHat then gets the guarded
    wrapper/symlink action after its deploy barrier, as the provisioner's
    bring-up ran between its two deploys. Same error contract:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing transaction or
    shell.
    """
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)

    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if redhat:
        await run(redhat, remove_uv_redhat)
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
        if entry.get("family") in {*DEPROVISIONERS, "RedHat"}
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning uv on: {', '.join(hosts)} ==")
    try:
        await deprovision_uv(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== uv removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
