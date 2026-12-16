# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision git on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``git`` module drives the ``git`` binary and deliberately does not
install it (the baseline's ``requires_command`` gating is dropped, so with a
present repository directory a missing ``git`` exits 127 and surfaces as
``CommandNotFoundError`` when the probe does not mask it; tolerant reads map
the missing binary to ``None``/``[]``: ``GitHeadDetached``'s ``if`` compound,
``GitLocalCommit``'s trailing ``|| true``, ``GitRemoteBranchCommit``'s pipeline
into ``head -n1`` and ``GitConfig``'s global/system ``|| true``, while
``GitSshKeyConfigured`` probes ``ssh`` instead), and no demo host ships a usable
``git`` until it is asked for. Every operation command the git examples send
would therefore fail before doing anything; on a host where the repository
directory exists, the unmasked repo-scoped fact reads would fail too (on a
fresh host their directory guard short-circuits to the empty answer), so this
script installs the tooling first -- on every host family the shared inventory
holds, because all the sibling examples run on all of them.

The other example scripts in this directory assume git is already present on
their hosts and do not call this script to install it; they only import utility
functions such as :func:`inventory_parser` from here. Run this script separately
to provision the hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions git;
``--present False`` (``-p False``, also accepted as ``-p=False``) uninstalls it
and returns the hosts to their previous state. This script is responsible only
for installing and uninstalling supporting software, not for undoing changes
made by the example scripts. Each example undoes its own host changes: the
config, repository, guarded-checkout and worktree operation examples remove the
``/tmp`` repositories, checkouts and worktrees they create, and the fact
examples are read-only.

Provisioning is the reemote equivalent of one package-manager command per
family::

    sudo apt-get install -y git    # Ubuntu
    sudo dnf -y install git        # RedHat
    doas -n apk add git            # Alpine

Each is a real operation: the deploy yields its family's ``*.packages`` request
(``packages`` set to ``("git",)`` for every family, elevated), driven by ``run``
over the default ``Host.from_inventory`` factory, so it installs over the real
SSH transport and is idempotent on that manager's installed-packages fact -- a
host that already has the package plans no change and sends nothing. All three
families ship the ``git`` command under the same package name, so one request
per family covers the binary the module's commands and facts need.

The three deploys carry no ``when`` guard: the family is selected *before* the
deploy runs, because each half needs its own package manager and its own
escalator. :func:`provision_git` groups the inventory by ``family`` and drives
only the matching deploy, so a host is contacted exactly once and by the manager
that exists on it. Elevation differs the same way: ``apt``/``dnf`` write a
root-owned package database that ``sudo`` reaches, while the Alpine host has no
``sudo`` installed at all -- ``sudo apk add`` would die with ``sh: sudo: not
found`` before reaching ``apk`` -- so its request is flagged ``doas=True`` and
the driver runs passwordless ``doas -n``.

Deprovisioning reverses exactly that installation per family::

    sudo apt-get purge -y git      # Ubuntu
    sudo dnf -y remove git         # RedHat
    doas -n apk del git            # Alpine

Each removal deploy yields one ``*.packages`` request with ``present=False``,
fact-gated on the same installed-packages fact the installer rode, so a host
that never gained the package plans no change. The Alpine half removes the
``git`` apk itself, the Ubuntu half purges its deb and the RedHat half removes
its RPM. Repositories, checkouts, worktrees and local config the examples created
under ``/tmp`` are the examples' responsibility.

The module is both importable (``from provision_git import provision_git``) and a
standalone program. Pass the inventory file with ``--inventory`` (``-i``) and
the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/git/provision_git.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_git.py`` rather than ``install.py`` or ``provision.py``: the offline
example harness imports every example in one process, where a reused basename
would resolve ``from ... import`` against the wrong directory's cached helper.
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

# The Ubuntu deb that puts the ``git`` command on the PATH. A module-level
# tuple, so the request kwargs stay hashable and identical in the prepare and
# apply phases.
UBUNTU_GIT_PACKAGES = ("git",)

# The Enterprise Linux RPM that owns ``/usr/bin/git``.
REDHAT_GIT_PACKAGES = ("git",)

# The Alpine apk that owns ``/usr/bin/git``.
ALPINE_GIT_PACKAGES = ("git",)

# Families the git examples cover; an inventory entry of any other family is
# left alone entirely, matching the other examples' self-provisioning scope.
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
    """Build the parser shared by the git examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_git_apt(host: Host) -> Generator[OperationRequest]:
    """Install the ``git`` command with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install git``.
    """
    yield op(
        apt.packages,
        name="Install git",
        packages=UBUNTU_GIT_PACKAGES,
        sudo=True,
    )


def install_git_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the ``git`` command with ``dnf.packages``.

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, and the ``git`` RPM resolves on Enterprise Linux.
    The transaction writes the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install git",
        packages=REDHAT_GIT_PACKAGES,
        sudo=True,
    )


def install_git_apk(host: Host) -> Generator[OperationRequest]:
    """Install the ``git`` command with ``apk.packages``.

    Alpine's half of the step; ``apk.packages`` is idempotent on
    ``ApkInstalledPackages``. The request is flagged ``doas=True`` rather than
    ``sudo=True``: the Alpine host has no ``sudo``, and the driver runs the
    passwordless ``doas -n apk add git`` that its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install git",
        packages=ALPINE_GIT_PACKAGES,
        doas=True,
    )


def remove_git_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the git deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove git",
        packages=UBUNTU_GIT_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_git_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the git RPM (one branch-free, fact-gated request)."""
    yield op(
        dnf.packages,
        name="Remove git",
        packages=REDHAT_GIT_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_git_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the git apk.

    Flagged ``doas=True``: the Alpine host has no ``sudo`` and its
    ``/etc/doas.conf`` allows the passwordless ``apk del``.
    """
    yield op(
        apk.packages,
        name="Remove git",
        packages=ALPINE_GIT_PACKAGES,
        present=False,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager, its
# ``git``-providing package and its escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_git_apt,
    "RedHat": install_git_dnf,
    "Alpine": install_git_apk,
}

# Each family's teardown deploy, keyed exactly like PROVISIONERS.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_git_apt,
    "RedHat": remove_git_dnf,
    "Alpine": remove_git_apk,
}


async def provision_git(inventory: list[dict[str, Any]]) -> None:
    """Install git on every host of the three supported families.

    One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have, and an entry of an
    unknown family is left alone entirely. Returns nothing and prints nothing --
    the caller (this module's ``main``) owns the output -- while still mutating
    every matching host over SSH.

    Each ``run`` drives its deploy to completion over the real SSH transport and
    closes the hosts it opened. An unreachable host or a rejected escalation
    raises ``HostConnectionError`` / ``PrivilegeError``; a failed install raises
    ``CommandError`` naming the host and the package command. With no host of a
    family in the inventory that family's step is skipped.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_git(inventory: list[dict[str, Any]]) -> None:
    """Remove the git package on every supported inventory host.

    The mirror of :func:`provision_git`: group by ``family``, ``run`` that
    family's removal deploy from :data:`DEPROVISIONERS`, leave unknown families
    alone. Same error contract: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a
    failing transaction.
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
        help="whether git should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} git on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_git(inventory)
        else:
            await deprovision_git(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== git ready (git --version runs on the host) ==")
    else:
        print("== git removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
