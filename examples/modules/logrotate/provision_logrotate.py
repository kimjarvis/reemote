# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision logrotate on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``logrotate`` module drives the ``logrotate`` command line
(``logrotate -d``, ``logrotate -vf``, ``logrotate.rule``'s validation pass) and
manages the ``logrotate.timer`` unit, but it never installs anything, so on a
host without the binary the operations fail with ``sh: logrotate: not found``.
The version and status facts answer cleanly when the binary is absent, but with
nothing installed they merely report emptiness; installing the package first
makes every script in the directory demonstrate the real thing.

The other example scripts in this directory assume logrotate is already present
on their hosts and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser` from here. Run this script
separately to provision the hosts before the examples, or deprovision them
afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
logrotate; ``--present False`` (``-p False``, also accepted as ``-p=False``)
uninstalls it and returns the hosts to their previous state. This script is
responsible only for installing and uninstalling supporting software, not for
undoing changes made by the example scripts. Each example removes the artifacts
it creates -- the drop-ins the rule script writes, the timer state the service
script changes -- while ``logrotate_rotate.py`` forces a real rotation and
cannot restore the logs and state file it updates.

Provisioning is the reemote equivalent of the recommended installation command
for each supported family::

    sudo apt-get install -y logrotate     # Ubuntu, from the archive (often preinstalled)
    sudo dnf -y install logrotate         # RedHat, from the base repository
    doas apk add logrotate                # Alpine, from the community repository

Logrotate is the standard choice on Ubuntu and RedHat; on a minimal Alpine
container it is conditional, because services that log to stdout/stderr may not
need local rotation at all. The package carries not only the binary but the
main ``/etc/logrotate.conf`` the rotate and validate examples target, and on
systemd families the ``logrotate.timer`` unit the service example reconciles.
Stock repositories on all three families ship it, so there is no
vendor-repository step.

Each package step is a real, idempotent ``*.packages`` operation on its
family's installed-packages fact, so a host that already carries logrotate
plans no change and sends nothing. :func:`provision_logrotate` groups the
inventory by ``family`` and drives only the matching deploy, so no host is
contacted by a package manager it does not have; an entry of an unknown family
is left alone entirely. Stock Alpine ships no ``sudo``, only a passwordless
``doas``, so the Alpine requests escalate with ``doas=True`` while the Ubuntu
and RedHat requests use ``sudo=True``.

Deprovisioning reverses the installation per family in the same way:
``apt.packages`` with ``present=False`` and ``purge=True`` so the deb's config
tree goes with it, ``dnf.packages`` with ``present=False`` and
``apk.packages`` with ``present=False``. Each removal is idempotent on the
installed-packages fact, so a host that never carried logrotate plans no change.

The module is both importable (``from provision_logrotate import
inventory_parser``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``), for
example::

    uv run python examples/modules/logrotate/provision_logrotate.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_logrotate.py`` rather than ``install.py`` or ``provision.py``: the
offline example harness imports every example in one process, where a reused
basename would resolve ``from ... import`` against the wrong directory's cached
helper.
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
    run,
    validate_inventory,
)

# The logrotate package name is identical on all three families; a module-level
# tuple so the request kwargs stay hashable and identical in the prepare and
# apply phases.
LOGROTATE_PACKAGES = ("logrotate",)

# Families the logrotate examples cover; an inventory entry of any other family
# is left alone entirely, matching the other examples' provisioning scope.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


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
    """Build the parser shared by the logrotate examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_logrotate_apt(host: Host) -> Generator[OperationRequest]:
    """Install logrotate with ``apt.packages`` (Ubuntu).

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes the root-owned dpkg database, so ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install logrotate",
        packages=LOGROTATE_PACKAGES,
        sudo=True,
    )


def install_logrotate_dnf(host: Host) -> Generator[OperationRequest]:
    """Install logrotate with ``dnf.packages`` (RedHat).

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, so a host that already has the RPM plans no
    change. The transaction writes the root-owned rpm database, hence
    ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install logrotate",
        packages=LOGROTATE_PACKAGES,
        sudo=True,
    )


def install_logrotate_apk(host: Host) -> Generator[OperationRequest]:
    """Install logrotate with ``apk.packages`` (Alpine, which has no ``sudo``).

    The community repository carries the package on the stock image. Idempotent
    on the installed-packages fact; the request is flagged ``doas=True`` and the
    driver runs the passwordless ``doas -n apk add logrotate`` its doas config
    allows.
    """
    yield op(
        apk.packages,
        name="Install logrotate",
        packages=LOGROTATE_PACKAGES,
        doas=True,
    )


def remove_logrotate_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the logrotate deb with ``apt.packages`` (Ubuntu).

    One branch-free request, ``present=False`` and ``purge=True`` so the config
    tree goes with the binary; idempotent on ``AptPackages``. Elevated: the
    dpkg database is root-owned.
    """
    yield op(
        apt.packages,
        name="Remove logrotate",
        packages=LOGROTATE_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_logrotate_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the logrotate RPM with ``dnf.packages`` (RedHat).

    The RedHat mirror of the apt step: ``present=False`` renders
    ``dnf -y remove logrotate``, idempotent on the installed-packages fact, and
    ``sudo=True`` writes the root-owned rpm database.
    """
    yield op(
        dnf.packages,
        name="Remove logrotate",
        packages=LOGROTATE_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_logrotate_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the logrotate apk with ``apk.packages`` (Alpine, no ``sudo``).

    ``present=False`` renders ``apk del logrotate``; the request is flagged
    ``doas=True`` because the demo Alpine host escalates through passwordless
    ``doas``. Idempotent on the installed-packages fact.
    """
    yield op(
        apk.packages,
        name="Remove logrotate",
        packages=LOGROTATE_PACKAGES,
        present=False,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager and its
# escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_logrotate_apt,
    "RedHat": install_logrotate_dnf,
    "Alpine": install_logrotate_apk,
}

# Each family's teardown deploy; the same three families provision_logrotate
# knows.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_logrotate_apt,
    "RedHat": remove_logrotate_dnf,
    "Alpine": remove_logrotate_apk,
}


async def provision_logrotate(inventory: list[dict[str, Any]]) -> None:
    """Install logrotate on every supported host.

    The shared prerequisite the logrotate examples assume before their own
    gather or deploy. One ``run`` per family, driven by that family's deploy
    from :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so
    no host is contacted by a package manager it does not have, and a family
    with no host in the inventory is skipped. Returns nothing and prints
    nothing -- it is a pure helper; the caller owns the output. An unreachable
    host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failed install raises ``CommandError`` naming the
    host and the command.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_logrotate(inventory: list[dict[str, Any]]) -> None:
    """Remove logrotate on every supported host.

    The mirror of :func:`provision_logrotate`: one ``run`` per family, driven by
    that family's removal deploy from :data:`DEPROVISIONERS`. Unknown families
    are left alone entirely. Same error contract -- unreachable hosts and
    rejected escalations raise ``HostConnectionError`` / ``PrivilegeError``, a
    failing transaction raises ``CommandError`` naming the host.
    """
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether logrotate should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} logrotate on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_logrotate(inventory)
        else:
            await deprovision_logrotate(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== logrotate ready (logrotate rule/validate/rotate/service run) ==")
    else:
        print("== logrotate removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
