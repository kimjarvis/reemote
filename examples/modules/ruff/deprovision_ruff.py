# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision Ruff (and its uv carrier) after the ruff examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_ruff.py``, reversing its installs in the opposite order::

    rm -f src/reemote_demo.py src_demo/fixable.py; rmdir src src_demo   # unseed the demo
    rm -f /usr/local/bin/ruff             # the provisioner's system-PATH symlink
    uv tool uninstall ruff                    # every provisioned family
    sudo snap remove astral-uv                # Ubuntu and RedHat
    sudo systemctl disable --now snapd snapd.socket && sudo rm /snap /usr/sbin/uv
    sudo dnf -y remove snapd epel-release     # RedHat only
    doas apk delete uv                        # Alpine

An unprivileged :func:`_remove_seed` step runs first, deleting exactly the two
demo files ``provision_ruff`` seeded (and ``rmdir``-ing the ``src``/``src_demo``
trees only if they are left empty), so the login home returns to its pre-seed
state without touching any pre-existing sources. Two barriers mirror the
provision's shape. First the *unprivileged* ``ruff.installed`` request with
``present=False``: it reads the installed-ruff version fact and, when Ruff is
there, runs ``uv tool uninstall ruff`` in the connecting user's tool bin -- uv
must still be on the PATH for that, which is why it goes after the unseed. Then
the same uv teardown ``provision_uv.py --inventory inventory.json --present False`` performs: the snap
removal (both snap families), the snapd unit stop-and-disable and package removal
plus the guarded wrapper/``/snap`` cleanup action on RedHat, or the ``uv`` apk
deletion on Alpine.
RedHat's snapd and epel-release are removed because ``provision_ruff`` installed
them; Ubuntu's base-image snapd stays.

The module is runnable on its own::

    uv run python examples/modules/ruff/deprovision_ruff.py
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
    apk,
    dnf,
    gather_action,
    op,
    ruff,
    run,
    snap,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_ruff import (
    EPEL_PACKAGES,
    SNAPD_PACKAGES,
    UV_PACKAGES,
    UV_SNAPS,
)

# The unprivileged unseed: removes exactly the two files provision_ruff wrote in
# the login home, then rmdir's the trees only when they are left empty (so a
# pre-existing ``src`` with the user's own sources is never touched -- ``rmdir``
# cannot remove a non-empty directory). The trailing ``true`` keeps the action's
# exit status 0 when a directory is busy or absent.
SEED_CLEANUP_COMMAND = (
    "rm -f src/reemote_demo.py src_demo/fixable.py; "
    "rmdir src src_demo 2>/dev/null; true"
)

# Same guarded side-effect reversal as the uv teardown: the /usr/sbin wrapper
# and the /snap symlink the RedHat bring-up wrote, no-ops where absent.
SNAP_SIDE_EFFECTS_CLEANUP_COMMAND = (
    "sh -c 'if [ -x /usr/sbin/uv ]; then rm -f /usr/sbin/uv; fi; "
    "if [ -L /snap ]; then rm /snap; fi'"
)

# The reversal of provision_ruff's PATH_LINK_COMMANDS, spelled per family the
# same way (the guard runs unprivileged, only the ``rm`` self-elevates). Only a
# symlink that still points into a uv tool bin is removed, so a link the host
# owned before provisioning -- or a distro package owning the path -- survives.
PATH_LINK_CLEANUP_COMMANDS = {
    family: (
        "t=$(readlink /usr/local/bin/ruff 2>/dev/null || true); "
        'case "$t" in */uv/tools/ruff/bin/ruff) ' f"{esc} rm -f /usr/local/bin/ruff ;; esac"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}


def remove_ruff(host: Host) -> Generator[OperationRequest]:
    """Uninstall Ruff through uv (unprivileged, fact-gated).

    ``ruff.installed`` with ``present=False`` reads the version fact and only
    then renders ``uv tool uninstall ruff``; the tool bin belongs to the
    connecting user, so no escalation flag.
    """
    yield op(
        ruff.installed,
        name="Remove ruff",
        present=False,
        installer="uv",
    )


def remove_uv_snap_only(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: remove the astral-uv snap; its snapd is image-owned, keep."""
    yield op(
        snap.package,
        name="Remove uv",
        packages=UV_SNAPS,
        present=False,
        sudo=True,
    )


def remove_uv_redhat(host: Host) -> Generator[OperationRequest]:
    """RedHat: snap, then units, then packages -- reverse of the bring-up."""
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
    """Alpine: delete the uv apk; ``doas`` because there is no ``sudo``."""
    yield op(
        apk.packages,
        name="Remove uv",
        packages=UV_PACKAGES,
        present=False,
        doas=True,
    )


# Families provision_ruff installs uv on; the ruff removal runs across exactly
# this set before any uv carrier is touched.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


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


async def _unlink_ruff(entries: list[dict[str, Any]]) -> None:
    """Remove provision_ruff's /usr/local/bin/ruff symlink, family by family.

    Runs before the uv teardown: ``ruff.installed(present=False)`` resolves the
    tool through the very symlink this removes, and uv must still be on PATH
    for the uninstall itself. One unprivileged ``Shell`` action per family
    group mirrors :func:`provision_ruff._link_ruff_on_path`; a non-zero exit is
    raised as a ``CommandError`` naming the host and the command.
    """
    for family, command in PATH_LINK_CLEANUP_COMMANDS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if not group:
            continue
        hosts = [Host.from_inventory(entry) for entry in group]
        try:
            results = await gather_action(hosts, Shell, command=command)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, command, result["exit_status"], result["stderr"]
                )


async def _remove_seed(entries: list[dict[str, Any]]) -> None:
    """Delete the two demo files ``provision_ruff`` seeded in each login home.

    The unprivileged mirror of ``provision_ruff._seed_demo_tree``: it removes only
    the exact files the seed wrote (never a directory's other contents), then
    rmdir's the possibly-empty trees, so a pre-existing ``src`` belonging to the
    user survives untouched. Fresh ``Host`` objects are built and closed here; a
    non-zero exit is raised as a ``CommandError`` naming the host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=SEED_CLEANUP_COMMAND)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, SEED_CLEANUP_COMMAND, result["exit_status"], result["stderr"]
            )


async def deprovision_ruff(inventory: list[dict[str, Any]]) -> None:
    """Remove Ruff everywhere, then the uv stack per family.

    The mirror of ``provision_ruff``: the user-level tool goes first (it needs
    uv), then each family's uv carrier. Unknown families are never contacted.
    Same error contract: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a
    failing transaction or shell.
    """
    supported = [entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES]
    if supported:
        await _remove_seed(supported)
        await _unlink_ruff(supported)
        await run(supported, remove_ruff)

    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if ubuntu:
        await run(ubuntu, remove_uv_snap_only)

    alpine = [entry for entry in inventory if entry.get("family") == "Alpine"]
    if alpine:
        await run(alpine, remove_uv_apk)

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
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning ruff on: {', '.join(hosts)} ==")
    try:
        await deprovision_ruff(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== ruff removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
