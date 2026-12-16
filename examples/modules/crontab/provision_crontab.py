# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the cron daemon on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``crontab`` module manages scheduled entries -- per-user cron tables
and system files under ``/etc/cron.d`` -- but deliberately does not install or
start the cron daemon those entries need. The ``crontab`` command comes from the
distribution's cron package on Ubuntu and RedHat and from BusyBox's setuid
wrapper on Alpine, and the daemon itself is ``cron`` under systemd on Ubuntu and
``crond`` under systemd on RedHat or OpenRC on Alpine.

The other example scripts in this directory assume the cron package and daemon
are already present on their hosts and do not call this script to install them;
they only import utility functions such as :func:`inventory_parser` and
:func:`privilege_kwargs` from here. Run this script separately to provision the
hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions the
cron package and starts and enables the daemon on every host of the three
supported families:

* **Ubuntu** installs the ``cron`` deb through ``apt.packages`` and enables and
  starts the systemd ``cron`` unit -- the equivalent of::

      sudo apt update
      sudo apt install -y cron
      sudo systemctl enable --now cron

* **RedHat** (RHEL, Rocky, Alma, CentOS) installs the ``cronie`` RPM through
  ``dnf.packages`` and enables and starts the systemd ``crond`` unit -- the
  equivalent of::

      sudo dnf install -y cronie
      sudo systemctl enable --now crond

* **Alpine** installs ``busybox-suid`` through ``apk.packages`` (the setuid
  wrapper that gives the login user a working ``crontab`` binary; the base
  image already carries BusyBox's ``crond`` and its OpenRC init script) and
  enables and starts the OpenRC ``crond`` service -- the equivalent of::

      doas apk update
      doas apk add busybox-suid
      doas rc-service crond start
      doas rc-update add crond default

  Alpine's alternative ``dcron``/``cronie`` daemons are deliberately not
  installed: the base image's ``crond`` plus ``busybox-suid`` is the minimal
  change that supplies both the daemon and the user ``crontab`` command.

The package install and the service start ride separate ``run`` calls per
family. A deploy's prepare phase gathers every fact before any of its commands
run, so a service request planned in the same deploy as the package request
would look for a unit or init script the package has not created yet. Both
steps are idempotent and fact-gated: ``apt.packages``/``dnf.packages``/
``apk.packages`` compare against the installed-packages fact, while
``systemd.service`` and ``openrc.service`` compare against the unit/service
state and enablement facts. A host already carrying the package and a running,
enabled daemon therefore plans no change and sends nothing.

Elevation follows the family: Ubuntu and RedHat use ``sudo=True`` while Alpine
uses ``doas=True`` because stock Alpine ships no ``sudo`` binary, only
passwordless ``doas``. Every request is fact-gated, so a converged host plans no
change, and an entry of any other family is left alone entirely.

``--present False`` (``-p False``, also accepted as ``-p=False``) reverses that
provisioning in the order package removal requires: it stops and disables the
service (``systemd.service`` or ``openrc.service`` with ``running=False``,
``enabled=False``) and then removes the package (``apt.packages``,
``dnf.packages`` or ``apk.packages`` with ``present=False``). The removal is
idempotent too, so a second deprovisioning run plans no change. This script is
responsible only for installing and removing supporting software, not for
undoing every change made by the example scripts. Each example manages its own
entries -- ``crontab_crontab.py`` removes the user crontab entries it created
and ``crontab_cron_file.py`` removes the example entries and files and, where
the example created ``/etc/cron.d`` because the host had none, re-checks with
``CronFiles`` that no non-hidden regular cron files remain before removing the
directory itself recursively (so hidden entries, subdirectories, or files
created after the re-check are not protected).

Because reemote's SSH transport runs a non-login shell, the provisioned daemon
is the background ``cron``/``crond`` service; ``crontab -l`` reads the
connecting user's table once ``crontab`` is installed. The module is importable
(``from provision_crontab import provision_crontab``) and a standalone program.
Pass the inventory file with ``--inventory`` (``-i``) and the desired state with
``--present`` (``-p``), for example::

    uv run python examples/modules/crontab/provision_crontab.py --inventory inventory.json --present True
    uv run python examples/modules/crontab/provision_crontab.py --inventory inventory.json --present False

The basename is deliberately ``provision_crontab.py`` rather than
``provision.py`` or ``install.py``: the offline example harness imports every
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
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    dnf,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)

# Families the crontab examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: Ubuntu and RedHat ship sudo, while stock
# Alpine ships no sudo binary and uses passwordless doas.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The families whose cron daemon is managed by systemd; Alpine uses OpenRC.
SYSTEMD_FAMILIES = ("Ubuntu", "RedHat")

# Per-family cron package names and daemon unit/service names. Module-level
# tuples so the request kwargs stay hashable and identical in the prepare and
# apply phases.
UBUNTU_CRON_PACKAGES = ("cron",)
REDHAT_CRON_PACKAGES = ("cronie",)
ALPINE_CRON_PACKAGES = ("busybox-suid",)

UBUNTU_CRON_UNIT = "cron"
REDHAT_CRON_UNIT = "crond"
ALPINE_CRON_SERVICE = "crond"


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
    """Build the parser shared by the crontab examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def install_cron_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install the Ubuntu cron package with ``apt.packages``.

    One branch-free request, idempotent on the ``AptPackages`` fact: a host that
    already has ``cron`` plans no change and sends nothing. Installing writes
    the root-owned dpkg database, hence ``sudo=True``. The service enable/start
    rides a separate deploy because the unit exists only after the package
    installs.
    """
    yield op(
        apt.packages,
        name="Install cron",
        packages=UBUNTU_CRON_PACKAGES,
        sudo=True,
    )


def remove_cron_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Remove the Ubuntu cron package with ``apt.packages``.

    The Ubuntu deprovisioning half, after the service has been stopped and
    disabled: ``present=False`` is fact-gated, so an already absent package
    plans no change. The dpkg database is root-owned, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Remove cron",
        packages=UBUNTU_CRON_PACKAGES,
        present=False,
        sudo=True,
    )


def install_cron_redhat(host: Host) -> Generator[OperationRequest]:
    """Install the RedHat cronie package with ``dnf.packages``.

    The RedHat half of the package step. ``cronie`` supplies both the
    ``crontab`` command and the ``crond`` systemd unit; ``dnf.packages`` is
    idempotent on the installed-packages fact and the rpm database is
    root-owned, hence ``sudo=True``. The service enable/start rides a separate
    deploy because the unit exists only after the RPM installs.
    """
    yield op(
        dnf.packages,
        name="Install cronie",
        packages=REDHAT_CRON_PACKAGES,
        sudo=True,
    )


def remove_cron_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove the RedHat cronie package with ``dnf.packages``.

    The RedHat deprovisioning half, after the service has been stopped and
    disabled: ``present=False`` is fact-gated, so an already absent package
    plans no change. The rpm database is root-owned, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Remove cronie",
        packages=REDHAT_CRON_PACKAGES,
        present=False,
        sudo=True,
    )


def install_cron_alpine(host: Host) -> Generator[OperationRequest]:
    """Install Alpine's ``busybox-suid`` package with ``apk.packages``.

    The Alpine half of the package step: the base image already carries BusyBox
    ``crond`` and its OpenRC init script, while ``busybox-suid`` supplies the
    setuid ``crontab`` applet the login user needs. ``apk.packages`` is
    idempotent on the ``ApkInstalledPackages`` fact; the request is flagged
    ``doas=True`` because stock Alpine has no ``sudo`` and the driver runs the
    passwordless ``doas -n apk add`` its doas configuration allows.
    """
    yield op(
        apk.packages,
        name="Install busybox-suid",
        packages=ALPINE_CRON_PACKAGES,
        doas=True,
    )


def remove_cron_alpine(host: Host) -> Generator[OperationRequest]:
    """Remove Alpine's ``busybox-suid`` package with ``apk.packages``.

    The Alpine deprovisioning half, after the service has been stopped and
    disabled: ``present=False`` is fact-gated, so an already absent package
    plans no change. The request is flagged ``doas=True`` because stock Alpine
    has no ``sudo``.
    """
    yield op(
        apk.packages,
        name="Remove busybox-suid",
        packages=ALPINE_CRON_PACKAGES,
        present=False,
        doas=True,
    )


def start_cron_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Enable and start the Ubuntu systemd ``cron`` unit.

    The second pass of :func:`provision_crontab` for Ubuntu, after the package
    deploy has installed the unit file. ``systemd.service`` reads the unit state
    first, so a host whose package install already brought the daemon up yields
    no command; the request fills the gap where ``cron`` is stopped, disabled or
    both. Managing a system unit needs root, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Enable and start cron",
        service=UBUNTU_CRON_UNIT,
        running=True,
        enabled=True,
        sudo=True,
    )


def stop_cron_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the Ubuntu systemd ``cron`` unit.

    The first step of Ubuntu deprovisioning, before the package is removed.
    ``systemd.service`` is fact-gated, so an already stopped and disabled unit
    plans no change; managing the system unit needs root, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Stop and disable cron",
        service=UBUNTU_CRON_UNIT,
        running=False,
        enabled=False,
        sudo=True,
    )


def start_cron_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable and start the RedHat systemd ``crond`` unit.

    The RedHat half of the service second pass, after ``cronie`` has installed
    the ``crond`` unit file. ``systemd.service`` compares the desired state with
    the unit facts first, so a daemon the RPM already started is a no-op;
    managing the system unit needs root, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Enable and start crond",
        service=REDHAT_CRON_UNIT,
        running=True,
        enabled=True,
        sudo=True,
    )


def stop_cron_redhat(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the RedHat systemd ``crond`` unit.

    The RedHat half of the teardown's service step, run before the RPM is
    removed. ``systemd.service`` is fact-gated, so a host whose daemon is
    already down plans no change; managing the system unit needs root, hence
    ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Stop and disable crond",
        service=REDHAT_CRON_UNIT,
        running=False,
        enabled=False,
        sudo=True,
    )


def start_cron_alpine(host: Host) -> Generator[OperationRequest]:
    """Enable and start Alpine's OpenRC ``crond`` service.

    The Alpine half of the service second pass. The base image's ``crond`` init
    script is ``/etc/init.d/crond``; ``openrc.service`` compares the
    ``OpenrcServices`` and ``OpenrcEnabled`` words, so a daemon already running
    is a no-op. The request escalates with ``doas`` because stock Alpine has no
    ``sudo``.
    """
    yield op(
        openrc.service,
        name="Enable and start crond",
        service=ALPINE_CRON_SERVICE,
        running=True,
        enabled=True,
        doas=True,
    )


def stop_cron_alpine(host: Host) -> Generator[OperationRequest]:
    """Stop and disable Alpine's OpenRC ``crond`` service.

    The Alpine half of the teardown's service step, run before
    ``busybox-suid`` is removed. ``openrc.service`` stops ``crond`` only when
    ``OpenrcServices`` says started and drops it from the runlevel only when
    ``OpenrcEnabled`` says enabled; the request uses ``doas=True`` because
    stock Alpine has no ``sudo``.
    """
    yield op(
        openrc.service,
        name="Stop and disable crond",
        service=ALPINE_CRON_SERVICE,
        running=False,
        enabled=False,
        doas=True,
    )


# Each supported family's package install/remove deploy: its package manager,
# package set and escalator frozen into one request.
PACKAGE_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_cron_ubuntu,
    "RedHat": install_cron_redhat,
    "Alpine": install_cron_alpine,
}

PACKAGE_DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_cron_ubuntu,
    "RedHat": remove_cron_redhat,
    "Alpine": remove_cron_alpine,
}

# Each family's daemon enable/start and stop/disable deploy, keyed by family so
# systemd and OpenRC are addressed with their own service operation.
SERVICE_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": start_cron_ubuntu,
    "RedHat": start_cron_redhat,
    "Alpine": start_cron_alpine,
}

SERVICE_DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": stop_cron_ubuntu,
    "RedHat": stop_cron_redhat,
    "Alpine": stop_cron_alpine,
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


async def provision_crontab(inventory: list[dict[str, Any]]) -> None:
    """Install cron and start the daemon on every supported host.

    The shared prerequisite the crontab examples assume. Every supported family
    first runs its package install deploy from :data:`PACKAGE_PROVISIONERS` and
    then its service enable/start deploy from :data:`SERVICE_PROVISIONERS`, in
    two separate passes because a deploy's prepare phase reads facts before any
    of its commands run and the service does not exist until the package install
    lands. A family with no entry in the inventory is skipped and an unknown
    family is left alone entirely.

    Returns nothing and prints nothing -- it is a pure helper; the caller owns
    the output. An unreachable host or a rejected escalation raises
    ``HostConnectionError`` / ``PrivilegeError``; a failed package transaction
    or service command raises ``CommandError`` naming the host and command.
    """
    await _run_for_families(inventory, PACKAGE_PROVISIONERS)
    await _run_for_families(inventory, SERVICE_PROVISIONERS)


async def deprovision_crontab(inventory: list[dict[str, Any]]) -> None:
    """Stop the daemon and remove the cron package on every supported host.

    The mirror of :func:`provision_crontab`, returning nothing and printing
    nothing. The service stop/disable deploy from
    :data:`SERVICE_DEPROVISIONERS` runs first and the package removal deploy
    from :data:`PACKAGE_DEPROVISIONERS` second, so the daemon goes down before
    its package is removed. A family with no entry in the inventory is skipped
    and an unknown family is left alone entirely. Same error contract as the
    provisioner: ``HostConnectionError`` / ``PrivilegeError`` for transport and
    escalation failures, ``CommandError`` naming the host for a failing
    transaction or service command.
    """
    await _run_for_families(inventory, SERVICE_DEPROVISIONERS)
    await _run_for_families(inventory, PACKAGE_DEPROVISIONERS)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether crontab should be present (True) or absent (False)",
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
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} crontab on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_crontab(inventory)
        else:
            await deprovision_crontab(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== crontab ready (crontab -l and cron jobs run on the host) ==")
    else:
        print("== crontab removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
