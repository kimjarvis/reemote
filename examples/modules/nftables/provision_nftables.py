# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision nftables on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``nftables`` module drives the ``nft`` client and deliberately does
not install it (the baseline's ``requires_command`` gating is dropped, so a
missing binary surfaces as ``CommandNotFoundError`` rather than a silently
empty fact). ``nftables`` is supported and recommended on all three reemote
families -- Ubuntu, RedHat and Alpine -- and the Linux kernel's ``nf_tables``
packet-filtering framework is already present on every demo host; only the
user-space ``nft`` package is absent from some images (measured absent on the
AlmaLinux 10, CentOS 9 and both Alpine demo hosts).

The other example scripts in this directory assume nftables is already present
on their hosts and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser` and
:func:`privilege_kwargs` from here. Run this script separately to provision the
hosts before the examples, or deprovision them afterwards. It owns only that
supporting software: each example drops the demo table and staged file it
created itself.

``--present True`` (``-p True``, also accepted as ``-p=True``) promises the
``nft`` binary on every host of the three supported families. It is the reemote
equivalent of the documented distribution installs::

    sudo apt update && sudo apt install -y nftables    # Ubuntu
    sudo dnf install -y nftables                       # RedHat
    doas apk add nftables                              # Alpine (no sudo on stock images)

The ``nftables`` package names the ``nft`` CLI on all three families; Ubuntu
installs it through ``apt.packages`` under ``sudo``, RedHat through
``dnf.packages`` under ``sudo``, and Alpine through ``apk.packages`` under
passwordless ``doas`` (a stock Alpine image ships no ``sudo`` binary). Each
request is idempotent on that manager's installed-packages fact, so a converged
host plans no change.

Only the package is installed: this helper deliberately does **not** enable or
start the distribution's ``nftables`` service, and it does not write a
persistent ruleset. The examples manage ephemeral kernel state in a dedicated
``inet reemote_demo`` table and drop it again, so starting the service would be
unnecessary. More importantly, the shipped service rulesets can cut off remote
management: on Alpine the default ``/etc/nftables.nft`` can block incoming
connections including SSH once started, and many Ubuntu hosts already run
``ufw`` so raw rulesets need planning around it; RedHat's ``firewalld`` uses
the ``nftables`` backend. If you do want persistence, put rules in
``/etc/nftables.conf`` on Ubuntu, scripts referenced by
``/etc/sysconfig/nftables.conf`` (or ``/etc/nftables/``) on RedHat, and
``/etc/nftables.nft`` (or ``/etc/nftables.d/``) on Alpine, keep an out-of-band
console available, syntax-check first with ``nft -c -f <file>``, then enable
the service yourself -- ``systemctl enable --now nftables`` on Ubuntu and
RedHat, or ``rc-service nftables start`` plus ``rc-update add nftables boot``
on Alpine (Alpine's OpenRC script loads the rules and exits rather than
staying a background daemon; ``systemctl reload nftables`` or ``rc-service
nftables reload`` reapplies them). If a live ruleset locks you out, disable or
stop the service (``sudo systemctl disable --now nftables`` on systemd,
``rc-service nftables stop`` on Alpine).

``--present False`` (``-p False``, also accepted as ``-p=False``) reverses only
what provisioning installed. Before installing, a package-fact preflight
records which hosts lacked ``nftables``; the install deploy writes the marker
file :data:`MARKER_PATH` on those hosts. Teardown reads that marker first and
removes ``nftables`` (and the marker) only where provisioning added it. A
package the demo image already carried -- the Ubuntu demo hosts ship the tool,
and other namespaces such as fail2ban's nftables actions and firewalld expect
it -- is left untouched. Every request is fact-gated, so a
converged host or a second run plans no change.

The module is both importable (``from provision_nftables import
provision_nftables``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``), for
example::

    uv run python examples/modules/nftables/provision_nftables.py --inventory inventory.json --present True
    uv run python examples/modules/nftables/provision_nftables.py --inventory inventory.json --present False

The basename is deliberately ``provision_nftables.py`` rather than
``install.py`` or ``provision.py``: other example directories already own those
module names, and the offline example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against the
wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    ApkInstalledPackages,
    AptPackages,
    CommandError,
    DnfPackages,
    File,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    dnf,
    files,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# Families the nftables examples cover. All three reemote families are
# supported: Ubuntu, RedHat and Alpine packages all ship nftables, and every
# demo kernel carries nf_tables. An inventory entry of any other family is left
# alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: Ubuntu and RedHat ship passwordless sudo,
# while a stock Alpine image ships only passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The package owning the ``nft`` binary on every supported family. A
# module-level tuple, so the request kwargs stay hashable and identical in the
# two deploy phases.
NFTABLES_PACKAGES = ("nftables",)

# The installed-packages fact each family's preflight reads to decide whether
# provision_nftables is adding nftables or finding it already there.
PACKAGE_FACTS: dict[str, type] = {
    "Ubuntu": AptPackages,
    "RedHat": DnfPackages,
    "Alpine": ApkInstalledPackages,
}

# The host-side marker left by a provisioning run that installed ``nftables``
# itself. Teardown removes the package only when this marker exists, so a
# base-image-owned nftables (Ubuntu) is preserved; the marker is
# removed with the package.
MARKER_PATH = "/var/lib/reemote-nftables-installed"
MARKER_CONTENT = "nftables was installed by provision_nftables\n"

# Per-host preflight state gathered before the dry and apply phases. Offline
# the maps are empty: an unsupported host gets no marker written, and teardown
# treats a host without recorded preflight state as carrying a pre-existing
# package so it removes nothing.
NFTABLES_WAS_MISSING: dict[str, bool] = {}
MARKER_PRESENT: dict[str, bool] = {}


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
    """Build the parser shared by the nftables examples for their inventory path."""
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


def install_nftables_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install the ``nftables`` deb with ``apt.packages`` (Ubuntu).

    Idempotent on ``AptPackages``, so a host that already carries the package
    plans no change. When the preflight found it absent, the marker file is
    written right after the install so teardown knows this helper added it.
    Installing writes root-owned package manager state, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install nftables",
        packages=NFTABLES_PACKAGES,
        sudo=True,
    )
    if NFTABLES_WAS_MISSING.get(host.name, False):
        yield op(
            files.install,
            name="Record provisioning-installed nftables",
            content=MARKER_CONTENT,
            dest=MARKER_PATH,
            mode="0644",
            sudo=True,
        )


def remove_nftables_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Remove provisioning-installed ``nftables`` with ``apt.packages`` (Ubuntu).

    Yields nothing unless the deprovision preflight found this helper's marker
    on the host, so a base-image-owned package and unrelated host state are
    left alone. The marker is deleted after the package removal.
    """
    if not MARKER_PRESENT.get(host.name, False):
        return
    yield op(
        apt.packages,
        name="Remove provisioning-installed nftables",
        packages=NFTABLES_PACKAGES,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the nftables provisioning marker",
        path=MARKER_PATH,
        present=False,
        sudo=True,
    )


def install_nftables_redhat(host: Host) -> Generator[OperationRequest]:
    """Install the ``nftables`` RPM with ``dnf.packages`` (RedHat).

    Idempotent on ``DnfPackages``. On Enterprise Linux 8 and later nftables is
    the packet-filtering framework behind ``firewalld``, so the package is
    often already present; the preflight records whether this helper needs to
    add it. Installing writes the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install nftables",
        packages=NFTABLES_PACKAGES,
        sudo=True,
    )
    if NFTABLES_WAS_MISSING.get(host.name, False):
        yield op(
            files.install,
            name="Record provisioning-installed nftables",
            content=MARKER_CONTENT,
            dest=MARKER_PATH,
            mode="0644",
            sudo=True,
        )


def remove_nftables_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove provisioning-installed ``nftables`` with ``dnf.packages`` (RedHat).

    Yields nothing unless the deprovision preflight found this helper's marker
    on the host, so a pre-existing (often firewalld-owned) package is left
    alone. The marker is deleted after the package removal.
    """
    if not MARKER_PRESENT.get(host.name, False):
        return
    yield op(
        dnf.packages,
        name="Remove provisioning-installed nftables",
        packages=NFTABLES_PACKAGES,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the nftables provisioning marker",
        path=MARKER_PATH,
        present=False,
        sudo=True,
    )


def install_nftables_alpine(host: Host) -> Generator[OperationRequest]:
    """Install the ``nftables`` apk with ``apk.packages`` (Alpine).

    Idempotent on ``ApkInstalledPackages``. Installing writes the root-owned
    apk database, so the request is flagged ``doas=True``: a stock Alpine image
    has no ``sudo``, and the driver runs the passwordless ``doas -n apk add
    nftables`` its ``/etc/doas.conf`` allows. The shipped OpenRC ``nftables``
    service is not started or enabled.
    """
    yield op(
        apk.packages,
        name="Install nftables",
        packages=NFTABLES_PACKAGES,
        doas=True,
    )
    if NFTABLES_WAS_MISSING.get(host.name, False):
        yield op(
            files.install,
            name="Record provisioning-installed nftables",
            content=MARKER_CONTENT,
            dest=MARKER_PATH,
            mode="0644",
            doas=True,
        )


def remove_nftables_alpine(host: Host) -> Generator[OperationRequest]:
    """Remove provisioning-installed ``nftables`` with ``apk.packages`` (Alpine).

    Yields nothing unless the deprovision preflight found this helper's marker
    on the host. The removal writes the root-owned apk database under
    passwordless ``doas``; the marker is deleted after the package removal.
    """
    if not MARKER_PRESENT.get(host.name, False):
        return
    yield op(
        apk.packages,
        name="Remove provisioning-installed nftables",
        packages=NFTABLES_PACKAGES,
        present=False,
        doas=True,
    )
    yield op(
        files.file,
        name="Remove the nftables provisioning marker",
        path=MARKER_PATH,
        present=False,
        doas=True,
    )


# Each supported inventory family's provisioning and deprovisioning deploy --
# its package manager, elevated with sudo on Ubuntu and RedHat and passwordless
# doas on Alpine.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_nftables_ubuntu,
    "RedHat": install_nftables_redhat,
    "Alpine": install_nftables_alpine,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_nftables_ubuntu,
    "RedHat": remove_nftables_redhat,
    "Alpine": remove_nftables_alpine,
}


async def _record_missing_packages(inventory: list[dict[str, Any]]) -> None:
    """Gather each host's installed-packages fact into :data:`NFTABLES_WAS_MISSING`.

    One gather per supported family's own package fact, so no host is asked a
    command its package manager does not provide. Closed in a ``finally``.
    """
    NFTABLES_WAS_MISSING.clear()
    for family, fact in PACKAGE_FACTS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in entries]
        try:
            packages = await gather_fact(hosts, fact)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in entries:
            installed = {
                package["name"] for package in packages.get(entry["host"], [])
            }
            NFTABLES_WAS_MISSING[entry["host"]] = "nftables" not in installed


async def _record_markers(inventory: list[dict[str, Any]]) -> None:
    """Gather the provisioning marker into :data:`MARKER_PRESENT`.

    A host whose marker is an existing regular file is one this helper
    installed nftables on; every other host keeps its pre-existing package.
    """
    MARKER_PRESENT.clear()
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        markers = await gather_fact(hosts, File, MARKER_PATH)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for entry in entries:
        MARKER_PRESENT[entry["host"]] = isinstance(
            markers.get(entry["host"]), dict
        )


async def provision_nftables(inventory: list[dict[str, Any]]) -> None:
    """Install ``nft`` on every host of the three supported families.

    The standalone prerequisite every nftables example assumes is already in
    place -- they do not call this helper themselves. The package-fact
    preflight records which hosts lack ``nftables`` before any phase, then one
    ``run`` per family drives that family's deploy from :data:`PROVISIONERS`.
    The inventory is grouped by static ``family`` data, so no host is contacted
    by a package manager it does not have and an entry of an unknown family is
    skipped entirely. Returns nothing and prints nothing -- the caller owns the
    output. An unreachable host or a rejected escalation raises
    ``HostConnectionError`` / ``PrivilegeError``; a failing install raises
    ``CommandError`` naming the host and command.
    """
    await _record_missing_packages(inventory)
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_nftables(inventory: list[dict[str, Any]]) -> None:
    """Remove provisioning-installed ``nft`` on the supported families.

    The mirror of :func:`provision_nftables`, grouped by family and driven from
    :data:`DEPROVISIONERS`. A marker-file preflight tells each deploy whether
    this helper installed ``nftables`` on that host, so a base-image-owned or
    firewalld-owned package is preserved and only the provisioning delta is
    removed. Every request is fact-gated, so an already-clean host plans no
    change. Same error contract as provisioning.
    """
    await _record_markers(inventory)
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
        help="whether nftables should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} nftables on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_nftables(inventory)
        else:
            await deprovision_nftables(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== nftables ready (nft --version runs on the host) ==")
    else:
        print(
            "== deprovision complete (provisioning-installed nftables removed "
            "where present) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
