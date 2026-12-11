# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision snapd on the demo hosts after the snap examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_snap.py``, reversing its three actions on the only family that
helper touches::

    sudo snap set -s system proxy.http= proxy.https=  # what the examples set
    sudo systemctl disable --now snapd snapd.socket  # the bring-up's enable
    sudo rm /snap                                    # the bring-up's symlink
    sudo dnf -y remove snapd epel-release            # the two installs

RedHat is the only entry in :data:`DEPROVISIONERS` because it is the only
entry in ``provision_snap``'s table: Ubuntu ships snapd in its base image (the
provisioner installs nothing there, so the teardown must remove nothing --
purging it would be a change provisioning never made, against the base-image
KEEP rule), and the snap examples skip Alpine outright.

One step runs on both families, ahead of that table. ``snap_options.py`` writes
snapd's own ``system`` namespace, and a proxy is fleet-wide state rather than a
per-snap setting: while ``proxy.https`` names a host that does not exist, every
later store transaction fails with ``proxyconnect tcp: ... no such host`` -- the
next row of its own directory, and the ``uv`` and ``ruff`` provisioners. On RedHat
the setting would have disappeared by accident, with the package; on Ubuntu it
survives the boundary precisely because the KEEP rule forbids removing snapd, so
this teardown clears it wherever the client is installed. The unset runs through
``snap.options`` with empty values -- snapd's documented unset form -- and is
gated on a pre-deploy ``SnapOptions('system')`` snapshot: a host with no proxy set
receives no request at all, which is what lets a second, already-clean run of this
script converge instead of writing.

Within the RedHat deploy the order mirrors the install's reverse: the two
``systemd.service`` requests stop and disable the client's units first (the
bring-up enabled them), then one ``dnf.packages`` request with ``present=False``
removes the ``snapd`` RPM and the ``epel-release`` RPM that opened its
repository -- the union of both install sets, fact-gated, so a host that never
enabled EPEL plans no change on that name. The ``/snap`` symlink is not RPM
payload (``ln`` made it), so one guarded elevated ``Shell`` action removes it
after the deploy barrier; the ``[ -L ]`` test keeps the step a no-op where the
link was never made.

The module is runnable on its own::

    uv run python examples/modules/snap/deprovision_snap.py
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
    SnapOptions,
    dnf,
    gather_action,
    gather_fact,
    op,
    run,
    snap,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_snap import EPEL_PACKAGES, SNAPD_PACKAGES

# The bring-up's ``ln -s /var/lib/snapd/snap /snap`` side effect, guarded on the
# symlink existing so a host that never ran it answers exit 0 having changed
# nothing. ``rm`` (not ``rm -rf``): the test proves it is a link, and removing
# a link must never recurse into the directory it points at.
SNAP_LINK_CLEANUP_COMMAND = "sh -c 'if [ -L /snap ]; then rm /snap; fi'"

# Every family the snap examples touch, i.e. every family that has a ``snap``
# client to talk to snapd with. ``provision_snap`` installs it on RedHat and
# Ubuntu ships it, while Alpine is skipped outright.
SNAP_FAMILIES = ("Ubuntu", "RedHat")

# The two snapd-wide keys ``snap_options.py`` sets in the ``system`` namespace.
PROXY_KEYS = ("proxy.http", "proxy.https")

# An empty value is snapd's documented unset, and ``snap.options`` renders exactly
# that; the tuple is built from the names so the read below and the write here
# cannot drift apart.
UNSET_PROXY_OPTIONS = tuple(f"{key}=" for key in PROXY_KEYS)

# ``host.name`` -> that host has a proxy set in snapd's ``system`` namespace.
# Filled in control-side by :func:`main` from the ``SnapOptions`` fact before the
# unset deploy runs, so :func:`carries_proxy` reads a snapshot rather than a
# mutable fact and stays equal in both phases.
PROXIED: dict[str, bool] = {}


def carries_proxy(host: Host) -> bool:
    """``when`` guard: the snapshot says this host really has the proxy set."""
    return PROXIED.get(host.name) is True


def unset_system_proxy(host: Host) -> Generator[OperationRequest]:
    """Clear the fleet-wide proxy ``snap_options.py`` wrote, if it is set.

    One ``snap.options`` request on snapd's own namespace, elevated because the
    configuration is root-owned. The guard is what makes a host that never had the
    setting converge as a skip rather than as a write.
    """
    yield op(
        snap.options,
        name="Unset the snapd system proxy",
        packages=("system",),
        options=UNSET_PROXY_OPTIONS,
        sudo=True,
        when=carries_proxy,
    )


async def _read_proxied(entries: list[dict[str, Any]]) -> dict[str, bool]:
    """Read one host -> boolean map for :data:`PROXIED`, control-side.

    ``SnapOptions('system')`` is ``snap get -d system`` flattened to dotted keys,
    and reads ``{}`` on a host with no snapd at all, so this asks only the families
    the examples act on. A key set to the empty string is already unset: snapd
    keeps the name after ``snap set -s system proxy.http=``, so the test is on a
    non-empty value rather than on the key existing.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        options = await gather_fact(hosts, SnapOptions, "system")
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return {
        name: any(options[name].get(key) for key in PROXY_KEYS) for name in options
    }


def remove_snapd_dnf(host: Host) -> Generator[OperationRequest]:
    """Stop+disable the snapd units, then remove the RPMs that supplied them.

    Branch-free, three ordered requests: ``systemd.service`` with
    ``running=False`` and ``enabled=False`` reverses the bring-up's
    ``systemctl enable --now`` for each unit, fact-gated on the systemd
    state/enabled facts; the single ``dnf.packages`` request with
    ``present=False`` then removes the client and the EPEL release package,
    both idempotent on the installed-packages fact. All three write root-owned
    state, hence ``sudo=True``.
    """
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


# Only RedHat was provisioned; the table keys match provision_snap exactly.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": remove_snapd_dnf,
}


async def _clean_link(entries: list[dict[str, Any]]) -> None:
    """Fan the guarded ``/snap`` symlink removal out over ``entries``."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=SNAP_LINK_CLEANUP_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, f"sudo {SNAP_LINK_CLEANUP_COMMAND}", result["exit_status"], result["stderr"]
            )


async def deprovision_snap(inventory: list[dict[str, Any]]) -> None:
    """Tear snapd state back down on every Ubuntu and RedHat inventory host.

    The fleet-wide ``system`` proxy goes first, on both families: the read and the
    unset both need the ``snap`` client, which the RedHat deploy below removes. Then
    the mirror of ``provision_snap``: ``run`` the removal deploy, then the elevated
    symlink cleanup; entries of any other family are left alone. Same error
    contract: ``HostConnectionError`` / ``PrivilegeError`` for transport and
    escalation failures, ``CommandError`` naming the host for a failing transaction
    or shell.
    """
    eligible = [entry for entry in inventory if entry.get("family") in SNAP_FAMILIES]
    if eligible:
        PROXIED.clear()
        PROXIED.update(await _read_proxied(eligible))
        untouched = sorted(
            entry["host"] for entry in eligible if not PROXIED.get(entry["host"])
        )
        if untouched:
            print(
                "== Skipped (no snapd system proxy set): "
                + ", ".join(untouched)
                + " =="
            )
        await run(eligible, unset_system_proxy)

    removed: list[dict[str, Any]] = []
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await run(entries, deploy)
        removed.extend(entries)
    if removed:
        await _clean_link(removed)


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
        if entry.get("family") in SNAP_FAMILIES
    ]
    if not hosts:
        print("\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning snapd on: {', '.join(hosts)} ==")
    try:
        await deprovision_snap(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(
        "== snapd state reversed (proxy cleared, package removed where "
        "provisioning installed it; host back to its pre-provision state) =="
    )


if __name__ == "__main__":
    asyncio.run(main())
