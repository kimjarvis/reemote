# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the Caddy binary on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``caddy`` namespace drives the ``caddy`` executable that has to be
present -- ``caddy.config`` stages a Caddyfile and runs ``caddy validate``
against the spooled bytes before installing it, ``caddy.validate`` runs the
validator on the live file, and ``caddy.service`` reconciles a unit the package
owns. None of these install Caddy themselves, so on a host that ships no
``caddy`` the validate step exits 127 and the operation raises
``CommandNotFoundError`` (issue #107's ``caddy: command not found`` on a bare
EL10 where the config example ran before the package example).

The other example scripts in this directory assume Caddy is already present on
their hosts and do not call this script to install it; they only import utility
functions such as :func:`inventory_parser` and :func:`privilege_kwargs` from
here. Run this script separately to provision the hosts before the examples, or
deprovision them afterwards. It owns only that supporting software: the example
scripts undo the artifacts they create themselves.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions Caddy
on the hosts of the three supported families -- Ubuntu, RedHat and Alpine. It
is the reemote equivalent of the vendors' documented install steps::

    sudo dnf -y install epel-release    # RedHat: the repo that carries caddy
    sudo dnf -y install caddy           # RedHat (via caddy.packages)
    sudo systemctl enable --now caddy   # RedHat: the package does not start it
    sudo apt-get update && sudo apt-get install -y caddy   # Ubuntu 24.04+
    curl <dl.cloudsmith.io>/public/caddy/stable/gpg.key ... # Ubuntu < 24.04:
    printf 'deb [signed-by=...] ...' ...             #  the jammy archive carries
    sudo apt-get update                              #  no caddy at all, so the
    sudo apt-get install -y caddy                    #  vendor Cloudsmith repo
                                                     #  is added first
    doas apk add caddy                  # Alpine (apk has no sudo)

``caddy.packages`` selects apt or dnf from the host's Linux family and is
idempotent on that manager's installed-packages fact; the library's
``update=True`` index refresh is intentionally non-idempotent, so this helper
passes it only when its package-fact preflight found Caddy absent, and a
converged host plans no change. It raises ``ValueError`` on any other family,
so Alpine is provisioned with ``apk.packages`` directly rather than through it.
On Enterprise Linux the package lives in EPEL, not the base repositories, so
the RedHat deploy installs ``epel-release`` as a leading request in the same
generator before the Caddy install -- one ``dnf`` transaction cannot see the
repository file another transaction of that same run writes, hence the two
ordered requests rather than one -- and records in a host marker when that
preflight found EPEL absent. Ubuntu is split by release: the issue #121 sweep
recorded ``E: Unable to locate package caddy`` on the 22.04 (jammy) host because
caddy only entered the Ubuntu archive in 24.04 (noble carries
``2.6.2-6ubuntu0.24.04.3`` in universe, resolute ``2.6.2-14``), so the helper
gathers ``LinuxDistribution`` over the Ubuntu entries first and drives two
deploys: releases from 24 up install straight from the archive, older ones get
Caddy's official Cloudsmith APT repository -- the ``apt.key`` stream +
``apt.repo`` pair ``deploy_caddy.py`` writes -- as leading requests in their
deploy. The Cloudsmith tree is ``any-version``, so no per-codename repository
text is needed, and a host whose major cannot be read falls into the vendor
group because that repository serves every Ubuntu release.

``--present False`` (``-p False``, also accepted as ``-p=False``) reverses that
installation and returns the hosts to their previous state, leaving unrelated
state alone. It stops and disables the systemd ``caddy`` unit on Ubuntu and
RedHat, removes the ``caddy`` package through each family's own packager
(``caddy.packages(present=False)`` on Ubuntu and RedHat, ``apk.packages`` on
Alpine), removes ``epel-release`` and the provisioning marker on RedHat only
when that marker records that provisioning installed EPEL (a pre-existing EPEL
is left alone), and on Ubuntu drops the Cloudsmith repository line and signing
keyring with fact-gated ``apt.repo``/``files.file`` removal requests. Every
step is fact-gated, so a converged host or a second run plans no change, and the
archive-install Ubuntu hosts without the vendor repository are a clean no-op
for those two requests.

The install writes the root-owned package database and, on Ubuntu, the APT state,
so every request is flagged for the family's escalator (``sudo`` on Ubuntu and
RedHat, ``doas`` on Alpine, which ships no ``sudo``). ``provision_caddy`` groups
the inventory by ``family`` -- the Ubuntu group additionally by its gathered
release -- and runs one ``run`` per deploy, so no host is contacted by a package
manager it does not have; an entry of an unknown family is left alone entirely.

``SUPPORTED_FAMILIES`` lists all three families. ``BECOME_METHODS`` and
:func:`privilege_kwargs` map each family to its escalation meta-parameter, the
utility the operations examples import for the family-aware requests.

The module is importable (``from provision_caddy import provision_caddy``) and
also a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/caddy/provision_caddy.py --inventory inventory.json --present True
    uv run python examples/modules/caddy/provision_caddy.py --inventory inventory.json --present False

The basename is deliberately ``provision_caddy.py`` rather than ``provision.py``:
the server example directory owns that module name, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper. It is
self-contained for the same reason -- it does not import another directory's
helper, since the harness re-imports each example with only its own directory on
``sys.path``.
"""

import argparse
import asyncio
import io
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    AptPackages,
    CommandError,
    DnfPackages,
    File,
    Host,
    HostConnectionError,
    InventoryError,
    LinuxDistribution,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    caddy,
    dnf,
    files,
    gather_fact,
    op,
    run,
    systemd,
    validate_inventory,
)

# Families the caddy examples cover. All three reemote families are supported:
# Ubuntu and RedHat carry Caddy through their package managers (the archive and
# Cloudsmith on Ubuntu, EPEL on Enterprise Linux), and Alpine ships it in its
# community repository. Any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: Ubuntu and RedHat ship passwordless sudo,
# while a stock Alpine image ships only passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The EPEL repository-release package, enabled on Enterprise Linux before Caddy so
# the binary resolves there on a bare EL9/EL10 host. A module-level tuple so the
# request kwargs stay hashable and identical across the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)

# The host-side record left by a provisioning run that installed ``epel-release``
# itself. Teardown removes EPEL only when this marker exists, so a repository
# that pre-dated provisioning is preserved; the marker is removed with it.
EPEL_STATE_PATH = "/var/lib/reemote-caddy-epel"
EPEL_STATE_CONTENT = "epel-release was installed by provision_caddy\n"

# Per-host preflight state gathered by :func:`provision_caddy` before either
# phase, and the teardown marker state gathered by :func:`deprovision_caddy`.
# Offline the mappings are empty: a host with no recorded state needs the index
# refresh, owns no provisioning marker, and its EPEL is treated as pre-existing.
CADDY_WAS_INSTALLED: dict[str, bool] = {}
EPEL_WAS_MISSING: dict[str, bool] = {}
EPEL_MARKER_PRESENT: dict[str, bool] = {}

# The Alpine community apk that owns the ``caddy`` executable. ``caddy.packages``
# does not support Alpine, so this is the apk name ``apk.packages`` installs.
CADDY_PACKAGES = ("caddy",)

# The first Ubuntu release whose own archive carries ``caddy`` (noble: universe
# has 2.6.2-6ubuntu0.24.04.3; the issue #121 sweep measured jammy's
# ``apt-cache policy caddy`` answer nothing at all). Releases below it get the
# vendor Cloudsmith repository instead.
UBUNTU_ARCHIVE_MAJOR = 24

# Snapshot of https://dl.cloudsmith.io/public/caddy/stable/gpg.key. ``apt.key``
# takes controller-side bytes, so keep one module-level stream for both
# execution phases (the article's ``vendor_repo.py`` embeds the same key for the
# same reason). Update this snapshot if Caddy rotates its signing key.
_CADDY_KEY_ARMOR = """\
-----BEGIN PGP PUBLIC KEY BLOCK-----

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
=wl92
-----END PGP PUBLIC KEY BLOCK-----
"""
CADDY_KEY = io.BytesIO(_CADDY_KEY_ARMOR.encode("ascii"))

# The key's long id (verified with ``gpg --list-packets`` against the snapshot
# above), which makes the install idempotent: a key ``AptKeys`` already reports
# in an apt keyring is not re-dearmored on every run.
CADDY_KEYID = "155B6D79CA56EA34"

# The vendor repository artifacts, repeated character-for-character by
# ``deploy_caddy.py`` (which imports these constants) and by this file's
# deprovision deploy (``apt.repo`` identifies a repository by its parsed
# ``src``, so the teardown line must match the install one exactly).
CADDY_KEY_DEST = "caddy-stable.gpg"
CADDY_KEYRING_PATH = f"/etc/apt/keyrings/{CADDY_KEY_DEST}"
CADDY_REPO_SRC = (
    "deb [signed-by=/etc/apt/keyrings/caddy-stable.gpg] "
    "https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main"
)
CADDY_REPO_FILENAME = "caddy-stable"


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
    """Build the parser shared by the caddy examples for their inventory path."""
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


def _ubuntu_major(info: dict[str, Any]) -> int:
    """The Ubuntu release major from a ``LinuxDistribution`` fact read.

    ``major`` arrives as ``"22.04"``-style text; only the leading integer
    decides archive availability, and an unreadable value returns ``0`` so the
    host lands in the vendor-repository group, which serves every release.
    """
    major = str(info.get("major") or "").split(".")[0]
    return int(major) if major.isdigit() else 0


def install_caddy_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, install Caddy, then start and enable its unit (RedHat).

    The ordered requests in one deploy, so the prepare and apply sequences
    match: the ``epel-release`` transaction first, a host marker immediately
    after it when the package-fact preflight found EPEL absent (so teardown can
    remove only an EPEL this helper added), then ``caddy.packages`` which reads
    the now-enabled repository, then ``systemd.service`` because the Enterprise
    Linux package installs the unit without starting or enabling it. The Caddy
    install passes ``update=True`` only when the preflight found Caddy absent,
    so the library's intentionally non-idempotent index refresh never fires on
    a converged host. All write root-owned state, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    if EPEL_WAS_MISSING.get(host.name, False):
        yield op(
            files.install,
            name="Record the provisioning-installed EPEL repository",
            content=EPEL_STATE_CONTENT,
            dest=EPEL_STATE_PATH,
            mode="0644",
            sudo=True,
        )
    refresh_caddy_index = not CADDY_WAS_INSTALLED.get(host.name, False)
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=refresh_caddy_index,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Start and enable Caddy",
        service="caddy",
        running=True,
        enabled=True,
        sudo=True,
    )


def install_caddy_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install Caddy from the Ubuntu archive with ``caddy.packages``.

    The deploy for releases from :data:`UBUNTU_ARCHIVE_MAJOR` up, whose universe
    component carries ``caddy``. The single ``apt-get install caddy`` request
    passes ``update=True`` only when the ``AptPackages`` preflight found Caddy
    absent, refreshing the archive index before the install while letting an
    already-provisioned host plan no change.
    """
    refresh_caddy_index = not CADDY_WAS_INSTALLED.get(host.name, False)
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=refresh_caddy_index,
        sudo=True,
    )


def install_caddy_ubuntu_vendor(host: Host) -> Generator[OperationRequest]:
    """Add Caddy's official Cloudsmith APT repository, then install from it.

    The deploy for Ubuntu releases below :data:`UBUNTU_ARCHIVE_MAJOR`: jammy
    has no ``caddy`` package in any archive component, so this is the
    three-request form of the vendor's own install instructions -- the
    :data:`CADDY_KEY` stream + :data:`CADDY_REPO_SRC` pair that
    ``deploy_caddy.py`` writes with the constants shared here. Each request is
    fact-gated (``apt.key`` on ``CADDY_KEYID`` through ``AptKeys``, ``apt.repo``
    on the parsed line through ``AptSources``, and the install on the package
    fact). ``update=True`` refreshes the index the new repository joined only
    when the preflight found Caddy absent, so a converged host plans nothing.
    Every one writes root-owned APT state, hence ``sudo=True``.
    """
    yield op(
        apt.key,
        name="Add Caddy signing key",
        src=CADDY_KEY,
        dest=CADDY_KEY_DEST,
        keyid=CADDY_KEYID,
        sudo=True,
    )
    yield op(
        apt.repo,
        name="Add Caddy APT repository",
        src=CADDY_REPO_SRC,
        filename=CADDY_REPO_FILENAME,
        sudo=True,
    )
    refresh_caddy_index = not CADDY_WAS_INSTALLED.get(host.name, False)
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=refresh_caddy_index,
        sudo=True,
    )


def install_caddy_alpine(host: Host) -> Generator[OperationRequest]:
    """Install Caddy with ``apk.packages`` (Alpine, which has no ``sudo``).

    ``caddy.packages`` raises ``ValueError`` on Alpine, so this branch names the
    apk directly. The request is flagged ``doas=True``; the driver runs the
    passwordless ``doas -n apk add caddy`` its doas config allows.
    """
    yield op(
        apk.packages,
        name="Install Caddy",
        packages=CADDY_PACKAGES,
        doas=True,
    )


# The provisioning deploys -- package manager and escalator per inventory
# family. ``caddy.packages`` serves Ubuntu and RedHat (it picks apt or dnf
# itself) and only Alpine bypasses it for the apk; RedHat leads with EPEL. The
# per-host preflight maps above gate the index refresh and EPEL marker. Ubuntu is
# absent: its deploy depends on the gathered release, so :func:`provision_caddy`
# splits that family by :data:`UBUNTU_ARCHIVE_MAJOR`.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": install_caddy_redhat,
    "Alpine": install_caddy_alpine,
}


def deprovision_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: stop/disable the unit, remove caddy, then the Cloudsmith repo.

    Four ordered, fact-gated requests: ``systemd.service`` down-and-disables
    ``caddy.service`` while the package still owns the unit file;
    ``caddy.packages(present=False)`` removes the package through apt (which
    also takes the owned ``/etc/caddy/Caddyfile``); ``apt.repo(present=False)``
    drops the repository line from ``caddy-stable.list``; and
    ``files.file(present=False)`` deletes the keyring the ``apt.key`` request
    wrote. On an archive-install host the last two plan no change because the
    repository line and keyring file are absent.
    """
    yield op(
        systemd.service,
        name="Stop and disable caddy",
        service="caddy",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        caddy.packages,
        name="Remove Caddy",
        present=False,
        sudo=True,
    )
    yield op(
        apt.repo,
        name="Remove the Caddy APT repository",
        src=CADDY_REPO_SRC,
        filename=CADDY_REPO_FILENAME,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the Caddy signing keyring",
        path=CADDY_KEYRING_PATH,
        present=False,
        sudo=True,
    )


def deprovision_redhat(host: Host) -> Generator[OperationRequest]:
    """RedHat: stop/disable the unit, remove caddy, then added EPEL.

    The ``epel-release`` removal and its marker-file cleanup are yielded only
    when the marker preflight found the record this helper wrote at provision
    time, so an EPEL that pre-dated provisioning is never removed.
    """
    yield op(
        systemd.service,
        name="Stop and disable caddy",
        service="caddy",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        caddy.packages,
        name="Remove Caddy",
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


def deprovision_alpine(host: Host) -> Generator[OperationRequest]:
    """Alpine: remove caddy through apk (``caddy.packages`` rejects Alpine)."""
    yield op(
        apk.packages,
        name="Remove Caddy",
        packages=CADDY_PACKAGES,
        present=False,
        doas=True,
    )


# The deprovisioning deploys -- one per supported family, each ordered so the
# unit is stopped while the package still owns its unit file and package
# removal precedes the Ubuntu repository cleanup and the RedHat EPEL marker
# check.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": deprovision_ubuntu,
    "RedHat": deprovision_redhat,
    "Alpine": deprovision_alpine,
}


async def provision_caddy(inventory: list[dict[str, Any]]) -> None:
    """Install the ``caddy`` binary on every host of the three supported families.

    The standalone prerequisite the directory's examples assume is already in
    place -- they do not call this helper themselves. Package-fact preflights
    record which hosts lack Caddy (gating ``update=True`` so converged hosts
    plan no change) and, on RedHat, which lack ``epel-release`` (so teardown
    knows whether provisioning installed EPEL itself). The Ubuntu entries are
    gathered through ``LinuxDistribution`` first and driven by the archive or
    the vendor-repository deploy according to their release major; the
    remaining families run their own deploy from :data:`PROVISIONERS`, so no
    host is contacted by a package manager it does not have and an entry of an
    unknown family is skipped entirely. Each ``run`` owns and closes its hosts;
    each preflight fact gather closes its own in a ``finally``. Returns nothing
    and prints nothing -- it is a pure helper; the caller (this module's
    ``main``) owns the output.

    An unreachable host or a rejected escalation raises ``HostConnectionError``
    / ``PrivilegeError``; a failing package transaction, key install or
    repository write raises ``CommandError`` naming the host and the command.
    """
    ubuntu_entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if ubuntu_entries:
        hosts = [Host.from_inventory(entry) for entry in ubuntu_entries]
        try:
            distributions = await gather_fact(hosts, LinuxDistribution)
            packages = await gather_fact(hosts, AptPackages)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in ubuntu_entries:
            installed = {
                package["name"] for package in packages.get(entry["host"], [])
            }
            CADDY_WAS_INSTALLED[entry["host"]] = "caddy" in installed
        archive = [
            entry
            for entry in ubuntu_entries
            if _ubuntu_major(distributions[entry["host"]]) >= UBUNTU_ARCHIVE_MAJOR
        ]
        vendor = [
            entry
            for entry in ubuntu_entries
            if _ubuntu_major(distributions[entry["host"]]) < UBUNTU_ARCHIVE_MAJOR
        ]
        if archive:
            await run(archive, install_caddy_ubuntu)
        if vendor:
            await run(vendor, install_caddy_ubuntu_vendor)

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
            CADDY_WAS_INSTALLED[entry["host"]] = "caddy" in installed
            EPEL_WAS_MISSING[entry["host"]] = not any(
                package in installed for package in EPEL_PACKAGES
            )

    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_caddy(inventory: list[dict[str, Any]]) -> None:
    """Remove the ``caddy`` binary on every host of the three supported families.

    The mirror of :func:`provision_caddy`: unknown families are left alone
    entirely, and each supported family runs its own ordered deploy from
    :data:`DEPROVISIONERS`. A marker-file preflight on RedHat tells its deploy
    whether this helper installed EPEL, so pre-existing EPEL is preserved. Every
    request is fact-gated, so a host that never had Caddy (or a second run)
    plans no change. Same error contract as provisioning:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing systemctl, package
    transaction or sources rewrite.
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
        help="whether caddy should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} caddy on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_caddy(inventory)
        else:
            await deprovision_caddy(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== caddy ready (caddy version runs on the host) ==")
    else:
        print("== caddy removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
