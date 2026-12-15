# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Ruby and RubyGems on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``gem`` module drives the ``gem`` client and deliberately does not
install it (the baseline's ``requires_command`` gating is dropped, so a missing
``gem`` surfaces as ``CommandNotFoundError`` rather than a silently empty fact),
and no demo host ships a usable ``gem`` until it is asked for. Every fact read
and every command the gem examples send would therefore fail before doing
anything, so this script installs the tooling first -- on every host family the
shared inventory holds, because all the sibling examples run on all of them.

The other example scripts in this directory assume RubyGems is already present
on their hosts and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser` from here. Run this script
separately to provision the hosts before the examples, or deprovision them
afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions Ruby
and RubyGems; ``--present False`` (``-p False``, also accepted as ``-p=False``)
uninstalls them and returns the hosts to their previous state. This script is
responsible only for installing and uninstalling supporting software, not for
undoing changes made by the example scripts. Each example undoes its own host
changes: the gem operation example removes the gems it installs and the store
it creates, and the fact examples are read-only.

Provisioning is the reemote equivalent of one package-manager command per
family::

    sudo apt-get install -y ruby-rubygems    # Ubuntu
    sudo dnf -y install rubygems             # RedHat
    doas apk add ruby                        # Alpine

Each is a real operation: the deploy yields its family's ``*.packages`` request
(``packages`` set to that family's name above, elevated), driven by ``run`` over
the default ``Host.from_inventory`` factory, so it installs over the real SSH
transport and is idempotent on that manager's installed-packages fact -- a host
that already has the package plans no change and sends nothing. Every
distribution ships the ``gem`` client inside its Ruby package set, but under a
different name and with a different split: Ubuntu's deb is ``ruby-rubygems``
(the historical ``rubygems`` name has no installation candidate on ``noble``),
Enterprise Linux's RPM is ``rubygems``, and Alpine has no separate rubygems
package at all -- there the ``ruby`` apk itself owns ``/usr/bin/gem``. Each
name depends on (or is) the ``ruby`` interpreter, so the one request brings both
the runtime and the client the module's commands and facts need. The examples
install pure-Ruby gems with no native extensions, so the lightweight runtime
package is sufficient and no compiler toolchain is installed here.

The three deploys carry no ``when`` guard: the family is selected *before* the
deploy runs, because each half needs its own package manager and its own
escalator. :func:`provision_gem` groups the inventory by ``family`` and drives
only the matching deploy, so a host is contacted exactly once and by the manager
that exists on it. Elevation differs the same way: ``apt``/``dnf`` write a
root-owned package database that ``sudo`` reaches, while the Alpine host has no
``sudo`` installed at all -- ``sudo apk add`` would die with ``sh: sudo: not
found`` before reaching ``apk`` -- so its request is flagged ``doas=True`` and
the driver runs passwordless ``doas -n``.

Deprovisioning reverses exactly that installation per family::

    sudo apt-get purge -y ruby-rubygems      # Ubuntu
    sudo dnf -y remove rubygems              # RedHat
    doas apk delete ruby                     # Alpine

Each removal deploy yields one ``*.packages`` request with ``present=False``,
fact-gated on the same installed-packages fact the installer rode, so a host
that never gained the package plans no change. The Alpine half removes the
``ruby`` apk itself -- the interpreter this helper installed for the ``gem``
command -- and the Ubuntu half purges its deb. Gems the examples installed into
the system gem tree disappear with the package's own payload directories;
user-scoped and relocated trees are the examples' responsibility.

The module is both importable (``from provision_gem import provision_gem``) and a
standalone program. Pass the inventory file with ``--inventory`` (``-i``) and
the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/gem/provision_gem.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_gem.py`` rather than ``install.py`` or ``provision.py``: the
flatpak, lxd, go, cargo, rustup and server example directories already own
those module names, and the offline example harness imports every example in
one process, where a reused basename would resolve ``from ... import`` against
the wrong directory's cached helper.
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

# The Ubuntu deb that puts ``gem`` (and the ``ruby`` interpreter it depends on)
# on the PATH. A module-level tuple, so the request kwargs stay hashable and
# identical in the prepare and apply phases.
UBUNTU_GEM_PACKAGES = ("ruby-rubygems",)

# The Enterprise Linux RPM that owns ``/usr/bin/gem`` -- the name the upstream
# Ansible role uses, and the one that actually resolves here (it pulls
# ``ruby``/``ruby-libs`` from AppStream).
REDHAT_GEM_PACKAGES = ("rubygems",)

# The Alpine apk that ships ``/usr/bin/gem``: Alpine folds RubyGems into the
# interpreter package, so a ``ruby-rubygems`` name does not exist there.
ALPINE_GEM_PACKAGES = ("ruby",)

# Families the gem examples cover; an inventory entry of any other family is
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
    """Build the parser shared by the gem examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_rubygems_apt(host: Host) -> Generator[OperationRequest]:
    """Install the Ruby interpreter and the ``gem`` client with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install ruby-rubygems``.
    """
    yield op(
        apt.packages,
        name="Install ruby-rubygems",
        packages=UBUNTU_GEM_PACKAGES,
        sudo=True,
    )


def install_rubygems_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the Ruby interpreter and the ``gem`` client with ``dnf.packages``.

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, and the ``rubygems`` RPM resolves on Enterprise
    Linux, pulling ``ruby`` and ``ruby-libs`` with it. The transaction writes
    the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install rubygems",
        packages=REDHAT_GEM_PACKAGES,
        sudo=True,
    )


def install_rubygems_apk(host: Host) -> Generator[OperationRequest]:
    """Install the Ruby interpreter (and with it ``gem``) with ``apk.packages``.

    Alpine's half of the step asks for ``ruby``, the apk that owns
    ``/usr/bin/gem``; ``apk.packages`` is idempotent on
    ``ApkInstalledPackages``. The request is flagged ``doas=True`` rather than
    ``sudo=True``: the Alpine host has no ``sudo``, and the driver runs the
    passwordless ``doas -n apk add ruby`` that its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install ruby",
        packages=ALPINE_GEM_PACKAGES,
        doas=True,
    )


def remove_rubygems_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the ruby-rubygems deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove ruby-rubygems",
        packages=UBUNTU_GEM_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_rubygems_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the rubygems RPM (one branch-free, fact-gated request)."""
    yield op(
        dnf.packages,
        name="Remove rubygems",
        packages=REDHAT_GEM_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_rubygems_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the ruby apk that carries Alpine's ``gem`` command.

    Flagged ``doas=True``: the Alpine host has no ``sudo`` and its
    ``/etc/doas.conf`` allows the passwordless ``apk delete``.
    """
    yield op(
        apk.packages,
        name="Remove ruby",
        packages=ALPINE_GEM_PACKAGES,
        present=False,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager, its
# ``gem``-providing package and its escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_rubygems_apt,
    "RedHat": install_rubygems_dnf,
    "Alpine": install_rubygems_apk,
}

# Each family's teardown deploy, keyed exactly like PROVISIONERS.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_rubygems_apt,
    "RedHat": remove_rubygems_dnf,
    "Alpine": remove_rubygems_apk,
}


async def provision_gem(inventory: list[dict[str, Any]]) -> None:
    """Install RubyGems on every host of the three supported families.

    One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have, and an entry of an
    unknown family is left alone entirely. Returns nothing and prints nothing --
    it is a pure helper; the caller (an example's ``main`` or this module's) owns
    the output.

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


async def deprovision_gem(inventory: list[dict[str, Any]]) -> None:
    """Remove the RubyGems packages on every supported inventory host.

    The mirror of :func:`provision_gem`: group by ``family``, ``run`` that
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
        help="whether RubyGems should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} RubyGems on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_gem(inventory)
        else:
            await deprovision_gem(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== gem ready (gem --version runs on the host) ==")
    else:
        print("== rubygems removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
