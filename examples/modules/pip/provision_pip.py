# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision pip's virtualenv tooling on the demo hosts.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/pip/``: the reemote
``pip`` module manages Python packages and virtualenvs, but it deliberately does
not install the interpreter or the tools those operations drive. The examples
need two pieces of supporting software on their hosts:

* the stock ``ensurepip`` wheel so ``python3 -m venv`` bootstraps pip into a new
  environment -- Ubuntu ships it in the separate ``python3-venv`` deb and
  Enterprise Linux in the ``python3-pip-wheel`` RPM;
* the standalone ``virtualenv`` tool (``python3-virtualenv`` on both supported
  families) that the ``pip.virtualenv`` example drives.

The other example scripts in this directory assume the supporting software is
already present on their hosts and do not call this script to install it; they
only import utility functions such as :func:`inventory_parser` and
:data:`SUPPORTED_FAMILIES` from here. Run this script separately to provision
the hosts before the examples, or deprovision them afterwards. Each example
undoes its own artifacts -- the disposable ``/tmp`` venv and staged files it
creates are removed again -- while this script is responsible only for the
supporting software, not for undoing every change made by the example scripts.

The recommended installation method per supported family is:

* **Ubuntu** -- install the stdlib venv wheel package and the virtualenv tool
  from Ubuntu's repositories::

      sudo apt update
      sudo apt-get install -y python3-venv python3-virtualenv

  Optionally install the system pip itself with
  ``sudo apt-get install -y python3-pip``. Modern Ubuntu marks the system
  interpreter as externally managed (PEP 668): a bare ``pip install`` against it
  is refused with an ``externally-managed-environment`` error, so creating a
  virtualenv with ``python3 -m venv`` (whose pip comes from ``python3-venv``) is
  the recommended way to install Python packages. Verify the tooling with
  ``python3 -m venv --help`` and ``virtualenv --version``.

* **RedHat** -- install the wheel package from the base repositories, enable
  EPEL only when no ``epel-release*`` package is installed yet, then install
  the virtualenv tool from EPEL with the ``crb`` repository enabled because its
  build needs ``python3-wheel-wheel`` from there::

      sudo dnf install -y python3-pip-wheel
      sudo dnf install -y epel-release  # only if no epel-release* is installed
      sudo dnf install -y --enablerepo=crb python3-virtualenv

  Optionally install the system pip itself with
  ``sudo dnf install -y python3-pip``. ``dnf install epel-release`` resolves the
  distribution's matching EPEL release package; on AlmaLinux 10 altarch EPEL is
  preinstalled as ``epel-release-almalinux-altarch`` and no ``epel-release``
  candidate exists, so the ``epel-release`` install is only attempted when the
  preflight finds no installed package whose name starts with
  ``epel-release``. Verify the tooling with ``python3 -m venv --help`` and
  ``virtualenv --version``.

The ``"Alpine"`` family is deliberately absent from :data:`SUPPORTED_FAMILIES`
and :data:`PROVISIONERS`: this provisioner and the module examples support only
``Ubuntu`` and ``RedHat``. An Alpine entry is never provisioned, never contacted
and never sent a package command, and the examples guard their requests with
``is_ubuntu_or_redhat`` (or filter their fact host list through the same
predicate).

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions the
supporting software on every host of the supported families, idempotently. On
Ubuntu it installs ``python3-venv`` and ``python3-virtualenv`` through
``apt.packages``. On RedHat a ``DnfPackages`` preflight checks whether any
installed package name starts with ``epel-release``; only when none is found
does the deploy install ``epel-release`` and drop the marker file
``/var/lib/reemote-pip-epel``, then it installs ``python3-pip-wheel`` and
``python3-virtualenv`` with ``enable_repos=("crb",)``. ``--present False``
(``-p False``, also accepted as ``-p=False``) removes the virtualenv tooling
it manages: Ubuntu purges ``python3-venv`` and ``python3-virtualenv`` with
``apt.packages(present=False, purge=True)`` (named packages only -- no bare
``apt-get autoremove``, which would also drop pre-existing orphans -- so
automatically installed dependencies may remain; a host already carrying
either named package loses it even if this helper did not install it);
RedHat removes ``python3-virtualenv`` and removes EPEL plus the marker only
when the marker preflight found the record this helper wrote.
``python3-pip-wheel`` is left installed at teardown even when this helper
installed it, because it is the base interpreter's wheel package, and any
pre-existing EPEL is left untouched. Every removal request is fact-gated (and
EPEL teardown marker-gated), so a second deprovision run plans no change.

The module is both importable (``from provision_pip import inventory_parser``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/pip/provision_pip.py --inventory inventory.json --present True
    uv run python examples/modules/pip/provision_pip.py --inventory inventory.json --present False

The basename is deliberately ``provision_pip.py`` rather than ``install.py`` or
``provision.py``: other example directories already own those module names, and
the offline example harness imports every example in one process, where a reused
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
    DnfPackages,
    File,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apt,
    dnf,
    files,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# Families the pip examples cover; an inventory entry of any other family is
# left alone entirely. See the module docstring for why Alpine is excluded.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The Ubuntu packages: the stdlib ensurepip wheel and the standalone virtualenv
# tool. Module-level tuples so the request kwargs stay hashable and identical
# in the prepare and apply phases.
UBUNTU_PACKAGES = ("python3-venv", "python3-virtualenv")

# The RedHat packages: the base-repository ensurepip wheel and the EPEL
# virtualenv tool, whose build needs python3-wheel-wheel from the disabled crb
# repo, enabled additively through ``enable_repos``.
REDHAT_PACKAGES = ("python3-pip-wheel", "python3-virtualenv")
REDHAT_REPOS = ("crb",)

# The RedHat package this helper removes again on teardown. python3-pip-wheel
# is deliberately kept installed even when this helper installed it, because it
# is the base interpreter's wheel package.
REDHAT_REMOVE_PACKAGES = ("python3-virtualenv",)

# On RedHat the virtualenv tool lives in EPEL, enabled via epel-release.
EPEL_PACKAGES = ("epel-release",)

# Marker dropped when this helper installed EPEL itself, so deprovisioning can
# remove EPEL again while preserving an EPEL that pre-dated provisioning.
EPEL_STATE_PATH = "/var/lib/reemote-pip-epel"
EPEL_STATE_CONTENT = "epel-release was installed by provision_pip\n"

# Per-host preflight maps filled by :func:`provision_pip` and
# :func:`deprovision_pip`; the deploys read only these static snapshots so
# their prepare and apply phases agree. Offline they are empty.
EPEL_WAS_MISSING: dict[str, bool] = {}
EPEL_MARKER_PRESENT: dict[str, bool] = {}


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
    """Build the parser shared by the pip examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install the Ubuntu wheel package and virtualenv tool with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has both packages plans no change.
    Installing writes system state, so the request is flagged ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install python3-venv and python3-virtualenv",
        packages=UBUNTU_PACKAGES,
        sudo=True,
    )


def install_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL when missing, record it if added, then install the RedHat tools.

    ``dnf.packages`` is idempotent on the installed-packages fact. The
    ``epel-release`` request and the marker are yielded only when the
    ``DnfPackages`` preflight found no installed package whose name starts with
    ``epel-release`` (AlmaLinux 10 altarch preinstalls
    ``epel-release-almalinux-altarch`` and has no ``epel-release`` candidate),
    so deprovisioning knows whether this helper added EPEL itself and the EPEL
    step plans no change on a host that already carries EPEL. ``files.install``
    writes the marker under ``/var/lib``, hence ``sudo=True`` on every request.
    """
    if EPEL_WAS_MISSING.get(host.name, False):
        yield op(
            dnf.packages,
            name="Install EPEL repository",
            packages=EPEL_PACKAGES,
            sudo=True,
        )
        yield op(
            files.install,
            name="Record the provisioning-installed EPEL repository",
            content=EPEL_STATE_CONTENT,
            dest=EPEL_STATE_PATH,
            mode="0644",
            sudo=True,
        )
    yield op(
        dnf.packages,
        name="Install python3-pip-wheel and python3-virtualenv",
        packages=REDHAT_PACKAGES,
        enable_repos=REDHAT_REPOS,
        sudo=True,
    )


def remove_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Purge the Ubuntu wheel package and virtualenv tool through ``apt.packages``.

    Named packages only, following the repository's provisioner convention: a
    bare ``apt-get autoremove`` would also drop orphans that predate the run.
    The request is fact-gated on the installed packages: a host with neither
    package plans no change, while either named package is purged whether or
    not this helper installed it.
    """
    yield op(
        apt.packages,
        name="Remove python3-venv and python3-virtualenv",
        packages=UBUNTU_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove the RedHat virtualenv tool and any EPEL this helper installed.

    The ``python3-virtualenv`` removal is fact-gated on the installed-packages
    fact (a host without it plans no change) and removes the package whether
    or not this helper installed it. ``python3-pip-wheel`` is deliberately left
    installed even when this helper installed it, because it is the base
    interpreter's wheel package. The ``epel-release`` removal and marker
    cleanup are yielded only when the marker preflight found the record this
    helper wrote at provision time, so an EPEL that pre-dated provisioning is
    never removed.
    """
    yield op(
        dnf.packages,
        name="Remove python3-virtualenv",
        packages=REDHAT_REMOVE_PACKAGES,
        present=False,
        sudo=True,
    )
    if EPEL_MARKER_PRESENT.get(host.name, False):
        yield op(
            dnf.packages,
            name="Remove the provisioning-installed EPEL repository",
            packages=EPEL_PACKAGES,
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove the EPEL provisioning marker",
            path=EPEL_STATE_PATH,
            present=False,
            sudo=True,
        )


# Each supported inventory family's provisioning and removal deploy. A family
# with no entry here is left alone entirely.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_ubuntu,
    "RedHat": install_redhat,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_ubuntu,
    "RedHat": remove_redhat,
}


async def provision_pip(inventory: list[dict[str, Any]]) -> None:
    """Install pip's supporting virtualenv tooling on every supported host.

    A ``DnfPackages`` preflight on the RedHat hosts records which of them have
    no installed package whose name starts with ``epel-release`` (AlmaLinux 10
    altarch carries ``epel-release-almalinux-altarch``), so the deploy installs
    EPEL and drops the marker only on a host that lacks it. Each preflight
    gather closes its own hosts in a ``finally``; then each family's deploy runs
    from :data:`PROVISIONERS`, so no host is contacted by a package manager it
    does not have and an unsupported entry is never connected. Returns nothing
    and prints nothing -- it is a pure helper; the caller owns the output.

    An unreachable host or a rejected escalation raises ``HostConnectionError``
    / ``PrivilegeError``; a failing package transaction or marker write raises
    ``CommandError`` naming the host and the command.
    """
    redhat_entries = [
        entry for entry in inventory if entry.get("family") == "RedHat"
    ]
    if redhat_entries:
        hosts = [Host.from_inventory(entry) for entry in redhat_entries]
        try:
            packages = await gather_fact(hosts, DnfPackages)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in redhat_entries:
            installed = {
                package["name"] for package in packages.get(entry["host"], [])
            }
            EPEL_WAS_MISSING[entry["host"]] = not any(
                name.startswith("epel-release") for name in installed
            )

    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_pip(inventory: list[dict[str, Any]]) -> None:
    """Remove pip's supporting virtualenv tooling on every supported host.

    The mirror of :func:`provision_pip`: unsupported families are left alone
    entirely, and each supported family runs its ordered deploy from
    :data:`DEPROVISIONERS`. A marker-file preflight on RedHat tells its deploy
    whether this helper installed EPEL, so pre-existing EPEL is preserved, and
    ``python3-pip-wheel`` is left in place even when this helper installed it.
    Every removal request is fact-gated (EPEL teardown also marker-gated), so
    a second run plans no change; a host that never provisioned still has
    installed virtualenv packages removed but keeps any pre-existing EPEL and
    ``python3-pip-wheel``. Same error contract: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing package transaction or marker removal.
    """
    redhat_entries = [
        entry for entry in inventory if entry.get("family") == "RedHat"
    ]
    if redhat_entries:
        hosts = [Host.from_inventory(entry) for entry in redhat_entries]
        try:
            markers = await gather_fact(hosts, File, EPEL_STATE_PATH)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in redhat_entries:
            EPEL_MARKER_PRESENT[entry["host"]] = isinstance(
                markers.get(entry["host"]), dict
            )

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
        help=(
            "whether pip's virtualenv tooling should be present (True) "
            "or absent (False)"
        ),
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
            "\n== No host in the 'Ubuntu' or 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} pip's "
        f"virtualenv tooling on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_pip(inventory)
        else:
            await deprovision_pip(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== pip virtualenv tooling ready "
            "(python3 -m venv and virtualenv run on the host) =="
        )
    else:
        print(
            "== pip virtualenv tooling removed "
            "(virtualenv packages and helper-installed EPEL removed; "
            "python3-pip-wheel kept) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
