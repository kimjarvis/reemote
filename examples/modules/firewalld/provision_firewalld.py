# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision firewalld on the RedHat demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``firewalld`` module drives ``firewall-cmd`` and deliberately does
not install or start the firewalld daemon. firewalld is packaged in the RedHat
archives, so the operation examples target the one family reemote supports for
firewalld -- ``dnf.packages`` under ``sudo`` on RedHat -- and leave hosts of any
other family (including the Alpine and Ubuntu demo hosts) alone entirely.

The other example scripts in this directory assume firewalld is already present
and running on their hosts and do not call this script to install it; they only
import utility functions such as :func:`inventory_parser` and
:data:`SUPPORTED_FAMILIES` from here. Run this script separately to provision
the hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
firewalld: on RedHat it installs the ``firewalld`` RPM through ``dnf.packages``
under ``sudo=True`` and then enables and starts the ``firewalld`` systemd unit
through ``systemd.service`` under ``sudo=True``. The package install and the
service start ride separate ``run`` calls because a deploy's prepare phase
gathers every fact before any of its commands run, so a service request planned
in the same deploy as the package request would look for a unit the RPM has not
installed yet. Both steps are idempotent and fact-gated, so a second
provisioning run plans no change.

``--present False`` (``-p False``, also accepted as ``-p=False``) reverses that
provisioning in the order teardown requires: it stops and disables the
``firewalld`` unit (``systemd.service`` with ``running=False``,
``enabled=False``), unloads ``xt_set`` on any host that still has firewalld
installed (``server.modprobe`` with ``present=False``), and then removes the
``firewalld`` RPM (``dnf.packages`` with ``present=False``). The module step
works around the Enterprise Linux ``ipset`` package's pre-uninstall scriptlet:
when ``xt_set`` is loaded the scriptlet unloads it and then ends on the failed
``[[ $? -ne 0 ]]`` test, exiting 1 and aborting the transaction after firewalld
is already removed. Because dnf removes ``ipset`` as part of firewalld's
dependency closure, unloading ``xt_set`` beforehand makes the scriptlet's
initial condition false, so dependency cleanup completes and leaves no
orphaned ``ipset`` package. A host where firewalld is not installed is not
selected for the module step, and the removal is fact-gated too, so a second
deprovisioning run plans no change. A host that was previously left with an
orphaned ``ipset`` package by the aborted transaction is not repaired
automatically: firewalld is already gone, so the module step is skipped and
the removal is a no-op there, and clearing that residue needs a one-off
``dnf remove ipset``.

This script is responsible only for installing and uninstalling supporting
software, not for undoing every change made by the example scripts. The
operation examples assume the daemon is running; each snapshots the firewalld
state it manages and restores its own artifacts in a restore pass. Lockdown and
panic examples leave the safe off state (their active modes are one-way remote
recovers), and ``firewalld_reload.py`` is a stateless reload with nothing to
undo -- all of which is documented in those scripts. Neither that example
residue nor any other demo artifact belongs in this provisioner.

Provisioning is the reemote equivalent of::

    sudo dnf install -y firewalld
    sudo systemctl enable --now firewalld

Deprovisioning is the equivalent of::

    sudo systemctl disable --now firewalld
    sudo modprobe -r xt_set    # when loaded, before the ipset %preun scriptlet runs
    sudo dnf remove -y firewalld

The module is both importable (``from provision_firewalld import provision_firewalld``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/firewalld/provision_firewalld.py --inventory inventory.json --present True
    uv run python examples/modules/firewalld/provision_firewalld.py --inventory inventory.json --present False

The basename is deliberately ``provision_firewalld.py`` rather than
``install.py`` or ``provision.py``: the offline example harness imports every
example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    DnfPackages,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    dnf,
    gather_fact,
    op,
    run,
    server,
    systemd,
    validate_inventory,
)

# Families the firewalld examples cover; an inventory entry of any other family
# is left alone entirely.
SUPPORTED_FAMILIES = ("RedHat",)

# The firewalld RPM and systemd unit name. Module-level constants so the request
# kwargs stay hashable and identical in the prepare and apply phases.
FIREWALLD_PACKAGE = "firewalld"
FIREWALLD_PACKAGES = (FIREWALLD_PACKAGE,)
FIREWALLD_UNIT = "firewalld"

# The module the ipset package's EL pre-uninstall scriptlet tries to unload.
# It exits 1 after a successful rmmod when this module is loaded, so the
# deprovisioner unloads it first while firewalld is still installed.
XT_SET_MODULE = "xt_set"


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the firewalld examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_firewalld_redhat(host: Host) -> Generator[OperationRequest]:
    """Install the RedHat firewalld package with ``dnf.packages``.

    The package pass of :func:`provision_firewalld`. ``dnf.packages`` is
    idempotent on the installed-packages fact and the rpm database is
    root-owned, hence ``sudo=True``. The service enable/start rides a separate
    deploy because the ``firewalld`` unit exists only after the RPM installs.
    """
    yield op(
        dnf.packages,
        name="Install firewalld",
        packages=FIREWALLD_PACKAGES,
        sudo=True,
    )


def unload_xt_set_redhat(host: Host) -> Generator[OperationRequest]:
    """Unload ``xt_set`` before dnf removes firewalld and its ipset dependency.

    The Enterprise Linux ``ipset`` package's pre-uninstall scriptlet unloads
    ``xt_set`` itself when the module is loaded, but its trailing
    ``[[ $? -ne 0 ]]`` test then exits 1 after the successful unload, aborting
    dnf's erase after firewalld is already removed. Unloading the module first
    makes that scriptlet's initial condition false, so dependency cleanup can
    remove ``ipset`` in the same transaction. ``server.modprobe`` is fact-gated
    on ``KernelModules``, so a host without the module plans no change; the
    caller runs this deploy only on hosts where firewalld is installed, so a
    never-provisioned host is never touched.
    """
    yield op(
        server.modprobe,
        name="Unload xt_set before removing ipset",
        module=XT_SET_MODULE,
        present=False,
        sudo=True,
    )


def remove_firewalld_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove the RedHat firewalld package with ``dnf.packages``.

    The package half of deprovisioning, after the service has been stopped and
    disabled and ``xt_set`` unloaded: ``present=False`` is fact-gated, so an
    already absent package plans no change. The rpm database is root-owned,
    hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Remove firewalld",
        packages=FIREWALLD_PACKAGES,
        present=False,
        sudo=True,
    )


def start_firewalld_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable and start the RedHat systemd ``firewalld`` unit.

    The service pass of :func:`provision_firewalld`, after the package deploy
    has installed the unit file. ``systemd.service`` reads the unit state first,
    so a host whose package install already brought the daemon up yields no
    command; the request fills the gap where ``firewalld`` is stopped, disabled
    or both. Managing the system unit needs root, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Enable and start firewalld",
        service=FIREWALLD_UNIT,
        running=True,
        enabled=True,
        sudo=True,
    )


def stop_firewalld_redhat(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the RedHat systemd ``firewalld`` unit.

    The first step of deprovisioning, before the package is removed.
    ``systemd.service`` is fact-gated, so an already stopped and disabled unit
    plans no change; managing the system unit needs root, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Stop and disable firewalld",
        service=FIREWALLD_UNIT,
        running=False,
        enabled=False,
        sudo=True,
    )


# The supported family's package install/remove deploy: its package manager,
# package set and escalator frozen into one request.
PACKAGE_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": install_firewalld_redhat,
}

PACKAGE_DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": remove_firewalld_redhat,
}

# The supported family's pre-removal module cleanup deploy, run only on hosts
# where firewalld is still installed.
MODULE_DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": unload_xt_set_redhat,
}

# The supported family's daemon enable/start and stop/disable deploy, keyed by
# family so the service operation is frozen into one request.
SERVICE_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": start_firewalld_redhat,
}

SERVICE_DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": stop_firewalld_redhat,
}


async def _run_for_families(
    inventory: list[dict[str, Any]],
    table: dict[str, Callable[[Host], Generator[OperationRequest]]],
) -> None:
    """Drive one family-keyed deploy table across the matching hosts.

    The shared body of the provision and deprovision helpers: for each family
    in ``table``, select its inventory entries by the static ``family`` key and
    ``run`` that family's deploy to completion. ``run`` materializes and closes
    its own hosts, so every table row is an independent barrier. An entry of a
    family the table does not know is left alone entirely.
    """
    for family, deploy in table.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def _unload_xt_set_before_removal(
    inventory: list[dict[str, Any]],
) -> None:
    """Unload ``xt_set`` on supported hosts where firewalld is installed.

    ``server.modprobe`` is fact-gated on the loaded module alone, so without a
    package check a deprovision on a never-provisioned host would unload an
    ``xt_set`` another tool loaded. One ``DnfPackages`` gather narrows the
    module deploy to hosts that still carry firewalld; every connection opened
    for the gather is closed in a ``finally`` and ``run`` owns the deploy's
    own hosts.
    """
    entries = [
        entry
        for entry in inventory
        if entry.get("family") in MODULE_DEPROVISIONERS
    ]
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        packages = await gather_fact(hosts, DnfPackages)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    installed = [
        entry
        for entry in entries
        if any(
            package["name"] == FIREWALLD_PACKAGE
            for package in packages.get(entry["host"], [])
        )
    ]
    if installed:
        await _run_for_families(installed, MODULE_DEPROVISIONERS)


async def provision_firewalld(inventory: list[dict[str, Any]]) -> None:
    """Install firewalld and start the daemon on every supported host.

    The shared prerequisite the firewalld examples assume. Every supported
    family first runs its package install deploy from
    :data:`PACKAGE_PROVISIONERS` and then its service enable/start deploy from
    :data:`SERVICE_PROVISIONERS`, in two separate passes because a deploy's
    prepare phase reads facts before any of its commands run and the service
    does not exist until the package install lands. A family with no entry in
    the inventory is skipped and an unknown family is left alone entirely.

    Returns nothing and prints nothing -- it is a pure helper; the caller owns
    the output. An unreachable host or a rejected escalation raises
    ``HostConnectionError`` / ``PrivilegeError``; a failed package transaction
    or service command raises ``CommandError`` naming the host and command.
    """
    await _run_for_families(inventory, PACKAGE_PROVISIONERS)
    await _run_for_families(inventory, SERVICE_PROVISIONERS)


async def deprovision_firewalld(inventory: list[dict[str, Any]]) -> None:
    """Stop the daemon and remove the firewalld package on every supported host.

    The mirror of :func:`provision_firewalld`, returning nothing and printing
    nothing. The service stop/disable deploy from
    :data:`SERVICE_DEPROVISIONERS` runs first, then the package-gated
    ``xt_set`` unload from :data:`MODULE_DEPROVISIONERS` for hosts that still
    carry firewalld, and the package removal deploy from
    :data:`PACKAGE_DEPROVISIONERS` last, so the daemon goes down and the
    ``ipset`` scriptlet is pre-empted before its package is removed. A host
    already left with orphaned ``ipset`` residue by an aborted earlier
    transaction is not repaired automatically because firewalld is gone and
    the fact-gated removal is a no-op there; clear that residue with a
    one-off ``dnf remove ipset``. A family with no entry in the inventory is
    skipped and an unknown family is left alone entirely. Same error contract
    as the provisioner:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing transaction,
    service or module command.
    """
    await _run_for_families(inventory, SERVICE_DEPROVISIONERS)
    await _unload_xt_set_before_removal(inventory)
    await _run_for_families(inventory, PACKAGE_DEPROVISIONERS)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether firewalld should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} "
        f"firewalld on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_firewalld(inventory)
        else:
            await deprovision_firewalld(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== firewalld ready (firewall-cmd runs on the host) ==")
    else:
        print("== firewalld removed where installed ==")


if __name__ == "__main__":
    asyncio.run(main())
