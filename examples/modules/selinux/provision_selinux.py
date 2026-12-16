# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision SELinux tooling on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``selinux`` module drives the SELinux user-space commands and
deliberately does not install them (a missing binary surfaces as
``CommandNotFoundError`` rather than a silently empty fact). The ``selinux``
examples are supported only on the ``"RedHat"`` OS family -- Ubuntu and Alpine
images ship SELinux disabled and without the policy tooling -- so this helper
touches only inventory entries whose ``"family"`` is ``"RedHat"``. Every other
family is skipped entirely.

``--present True`` (``-p True``, also accepted as ``-p=True``) promises the
SELinux command-line tooling on every RedHat host. The packages are the
distribution's own SELinux administration set:

- ``policycoreutils`` -- ``semanage``'s core, ``restorecon``, ``setsebool``,
  ``semodule`` and the ``getenforce``/``setenforce`` helpers;
- ``libselinux-utils`` -- ``getsebool`` and the other libselinux utilities;
- ``policycoreutils-python-utils`` -- the ``semanage`` Python policy tooling
  used by the boolean, port, login, fcontext and permissive-domain examples;
- ``policycoreutils-devel`` -- ``sepolicy``, the port-label query the
  ``SEPort`` fact uses when it is installed;
- ``checkpolicy`` -- ``checkmodule`` and ``semodule_package``, used by the
  policy-module example to compile and package a tiny ``.pp`` policy module;
- ``grub2-tools`` -- ``grubby``, used by the kernel-enabled example to
  reconcile the ``selinux=0`` kernel argument.

The install deploy drives ``dnf.packages`` under ``sudo`` (RedHat demo hosts
ship passwordless sudo). The request is idempotent on ``DnfPackages``, so a
converged host plans no change, and packages the demo image already carries
are left untouched. The module itself does not enable, disable or relabel
SELinux; the examples read and restore the host's mode and configuration
themselves.

``--present False`` (``-p False``, also accepted as ``-p=False``) reverses only
what provisioning installed. Before installing, a package-fact preflight
records which packages were absent on each host; the install deploy writes the
marker file :data:`MARKER_PATH` on those hosts listing exactly those package
names. Teardown reads the marker first and removes only the recorded packages
(and the marker) where provisioning added them. A package the demo image
already carried is left in place. Every request is fact-gated, so a converged
host or a second run plans no change.

The other example scripts in this directory assume the supporting software is
already present on their hosts and do not call this script to install it; they
only import utility functions such as :func:`inventory_parser` from here. Run
this script separately to provision the hosts before the examples, or
deprovision them afterwards. It owns only that supporting software: each
example restores the host policy state it changed.

The module is both importable (``from provision_selinux import
provision_selinux``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``), for
example::

    uv run python examples/modules/selinux/provision_selinux.py --inventory inventory.json --present True
    uv run python examples/modules/selinux/provision_selinux.py --inventory inventory.json --present False

The basename is deliberately ``provision_selinux.py`` rather than
``install.py`` or ``provision.py``: other example directories already own those
module names, and the offline example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against the
wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    DnfPackages,
    FileContents,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    dnf,
    files,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# Families the selinux examples cover. SELinux tooling and enforcing policy
# live on the RedHat demo images; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("RedHat",)

# The packages providing every SELinux command the examples drive. A
# module-level tuple, so the request kwargs stay hashable and identical in the
# two deploy phases.
SELINUX_PACKAGES = (
    "checkpolicy",
    "grub2-tools",
    "libselinux-utils",
    "policycoreutils",
    "policycoreutils-devel",
    "policycoreutils-python-utils",
)

# The host-side marker left by a provisioning run that installed packages
# itself. Its content lists the packages that were missing before the run, so
# teardown removes exactly that delta and preserves pre-existing packages.
MARKER_PATH = "/var/lib/reemote-selinux-installed"

# Per-host preflight state gathered before the dry and apply phases. Offline
# the maps are empty: an unsupported host gets no marker written, and teardown
# treats a host without recorded preflight state as carrying pre-existing
# packages so it removes nothing.
MISSING_PACKAGES: dict[str, tuple[str, ...]] = {}
MARKER_PACKAGES: dict[str, tuple[str, ...]] = {}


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
    """Build the parser shared by the selinux examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def _marker_content(packages: tuple[str, ...]) -> str:
    """Render the package list written to :data:`MARKER_PATH`."""
    return "".join(f"{name}\n" for name in packages)


def _parse_marker(text: str | None) -> tuple[str, ...]:
    """Parse the package list written to :data:`MARKER_PATH`."""
    if not text:
        return ()
    return tuple(line.strip() for line in text.splitlines() if line.strip())


def install_selinux_redhat(host: Host) -> Generator[OperationRequest]:
    """Install the SELinux tooling RPMs with ``dnf.packages`` (RedHat).

    Idempotent on ``DnfPackages``, so a host that already carries a package
    plans no change for it. When the preflight found packages absent, the
    marker file listing that delta is written right after the install so
    teardown knows this helper added them. Installing writes the root-owned
    rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install SELinux tooling",
        packages=SELINUX_PACKAGES,
        sudo=True,
    )
    missing = MISSING_PACKAGES.get(host.name, ())
    if missing:
        yield op(
            files.install,
            name="Record provisioning-installed SELinux tooling",
            content=_marker_content(missing),
            dest=MARKER_PATH,
            mode="0644",
            sudo=True,
        )


def remove_selinux_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove provisioning-installed SELinux tooling with ``dnf.packages``.

    Yields nothing unless the deprovision preflight read this helper's marker
    on the host, so a base-image-owned package and unrelated host state are
    left alone. The marker is deleted after the package removal.
    """
    recorded = MARKER_PACKAGES.get(host.name, ())
    if not recorded:
        return
    yield op(
        dnf.packages,
        name="Remove provisioning-installed SELinux tooling",
        packages=recorded,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the SELinux tooling provisioning marker",
        path=MARKER_PATH,
        present=False,
        sudo=True,
    )


async def _record_missing_packages(inventory: list[dict[str, Any]]) -> None:
    """Gather each RedHat host's installed-packages fact into :data:`MISSING_PACKAGES`.

    One gather for the supported host family, closed in a ``finally``.
    """
    MISSING_PACKAGES.clear()
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        packages = await gather_fact(hosts, DnfPackages)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for entry in entries:
        installed = {
            package["name"] for package in packages.get(entry["host"], [])
        }
        MISSING_PACKAGES[entry["host"]] = tuple(
            name for name in SELINUX_PACKAGES if name not in installed
        )


async def _record_markers(inventory: list[dict[str, Any]]) -> None:
    """Gather the provisioning marker into :data:`MARKER_PACKAGES`.

    A host whose marker names packages is one this helper installed them on;
    every other host keeps its pre-existing packages.
    """
    MARKER_PACKAGES.clear()
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        markers = await gather_fact(hosts, FileContents, MARKER_PATH)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for entry in entries:
        MARKER_PACKAGES[entry["host"]] = _parse_marker(
            markers.get(entry["host"])
        )


async def provision_selinux(inventory: list[dict[str, Any]]) -> None:
    """Install SELinux tooling on every RedHat host.

    The standalone prerequisite every selinux example assumes is already in
    place -- they do not call this helper themselves. The package-fact
    preflight records which hosts lack tooling before any phase, then one
    ``run`` drives :func:`install_selinux_redhat`. The inventory is filtered by
    static ``family`` data, so no host of another family is contacted at all.
    Returns nothing and prints nothing -- the caller owns the output. An
    unreachable host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failing install raises ``CommandError`` naming the
    host and command.
    """
    await _record_missing_packages(inventory)
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if entries:
        await run(entries, install_selinux_redhat)


async def deprovision_selinux(inventory: list[dict[str, Any]]) -> None:
    """Remove provisioning-installed SELinux tooling on RedHat hosts.

    The mirror of :func:`provision_selinux`, driven from
    :func:`remove_selinux_redhat`. A marker-file preflight tells the deploy
    whether this helper installed packages on that host, so a pre-existing
    package is preserved and only the provisioning delta is removed. Every
    request is fact-gated, so an already-clean host plans no change. Same
    error contract as provisioning.
    """
    await _record_markers(inventory)
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if entries:
        await run(entries, remove_selinux_redhat)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether SELinux tooling should be present (True) or absent (False)",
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
        print(f"\n== No host in the 'RedHat' family; nothing to {action} ==")
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} SELinux "
        f"tooling on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_selinux(inventory)
        else:
            await deprovision_selinux(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== SELinux tooling ready (semanage, sepolicy, checkmodule run on the host) ==")
    else:
        print(
            "== deprovision complete (provisioning-installed SELinux tooling "
            "removed where present) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
