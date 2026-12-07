# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the Caddy binary on the demo hosts before the caddy examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for the scripts under ``examples/modules/caddy/`` that drive
the ``caddy`` command line directly: ``caddy.config`` stages a Caddyfile and runs
``caddy validate`` against the spooled bytes before installing it, ``caddy.validate``
runs the validator on the live file, and ``caddy.service`` reconciles a unit the
package owns. None of these install Caddy themselves -- the reemote ``caddy``
namespace drives an executable that has to be present -- so on a host that ships
no ``caddy`` the validate step exits 127 and the operation raises
``CommandNotFoundError`` (issue #107's ``caddy: command not found`` on a bare EL10
where the config example ran before the package example). This helper makes the
binary available, so those examples demonstrate the real validate-and-install
flow rather than a missing-tool error.

Provisioning is the reemote equivalent of these shell commands::

    sudo dnf -y install epel-release    # RedHat: the repo that carries caddy
    sudo dnf -y install caddy           # RedHat (via caddy.packages)
    sudo apt-get update && sudo apt-get install -y caddy   # Ubuntu 24.04+
    curl <dl.cloudsmith.io>/public/caddy/stable/gpg.key ... # Ubuntu < 24.04:
    printf 'deb [signed-by=...] ...' ...             #  the jammy archive carries
    sudo apt-get update                              #  no caddy at all, so the
    sudo apt-get install -y caddy                    #  vendor Cloudsmith repo
                                                     #  is added first
    doas apk add caddy                  # Alpine (apk has no sudo)

``caddy.packages`` selects apt or dnf from the host's Linux family and is
idempotent on that manager's installed-packages fact, so a converged host sends
nothing; it raises ``ValueError`` on any other family, so Alpine is provisioned
with ``apk.packages`` directly rather than through it. On Enterprise Linux the
package lives in EPEL, not the base repositories, so the RedHat deploy installs
``epel-release`` as a leading request in the same generator before the Caddy
install -- one ``dnf`` transaction cannot see the repository file another
transaction of that same run writes, hence the two ordered requests rather than
one. Ubuntu is split by release: the issue #121 sweep recorded ``E: Unable to
locate package caddy`` on the 22.04 (jammy) host because caddy only entered the
Ubuntu archive in 24.04 (noble carries ``2.6.2-6ubuntu0.24.04.3`` in universe,
resolute ``2.6.2-14``), so the helper gathers ``LinuxDistribution`` over the
Ubuntu entries first and drives two deploys: releases from 24 up install
straight from the archive, older ones get Caddy's official Cloudsmith APT
repository -- the ``apt.key`` stream + ``apt.repo`` pair ``deploy_caddy.py``
writes -- as leading requests in their deploy. The Cloudsmith tree is
``any-version``, so no per-codename repository text is needed, and a host
whose major cannot be read falls into the vendor group because that repository
serves every Ubuntu release.

The install writes the root-owned package database and, on Ubuntu, the APT state,
so every request is flagged for the family's escalator (``sudo`` on Ubuntu and
RedHat, ``doas`` on Alpine, which ships no ``sudo``). ``provision_caddy`` groups
the inventory by ``family`` -- the Ubuntu group additionally by its gathered
release -- and runs one ``run`` per deploy, so no host is contacted by a package
manager it does not have; an entry of an unknown family is left alone entirely.

The module is importable (``from provision_caddy import provision_caddy``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/caddy/provision_caddy.py

The basename is deliberately ``provision_caddy.py`` rather than ``provision.py``:
the server example directory owns that module name, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper. It is
self-contained for the same reason -- it does not import another directory's
helper, since the harness re-imports each example with only its own directory on
``sys.path``.
"""

import asyncio
import io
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
    LinuxDistribution,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    caddy,
    dnf,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The EPEL repository-release package, enabled on Enterprise Linux before Caddy so
# the binary resolves there on a bare EL9/EL10 host. A module-level tuple so the
# request kwargs stay hashable and identical across the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)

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
# ``deploy_caddy.py`` (which imports these constants) and by the directory's
# teardown (``apt.repo`` identifies a repository by its parsed ``src``, and
# ``deprovision_caddy.py`` keeps its own copy of the same values).
CADDY_KEY_DEST = "caddy-stable.gpg"
CADDY_REPO_SRC = (
    "deb [signed-by=/etc/apt/keyrings/caddy-stable.gpg] "
    "https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main"
)
CADDY_REPO_FILENAME = "caddy-stable"


def _ubuntu_major(info: dict[str, Any]) -> int:
    """The Ubuntu release major from a ``LinuxDistribution`` fact read.

    ``major`` arrives as ``"22.04"``-style text; only the leading integer
    decides archive availability, and an unreadable value returns ``0`` so the
    host lands in the vendor-repository group, which serves every release.
    """
    major = str(info.get("major") or "").split(".")[0]
    return int(major) if major.isdigit() else 0


def install_caddy_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install Caddy with ``caddy.packages`` (RedHat/dnf).

    Two ordered requests in one branch-free deploy, so the prepare and apply
    sequences match: the ``epel-release`` transaction first, then
    ``caddy.packages(update=True)`` which reads the now-enabled repository. Both
    write the root-owned rpm database, hence ``sudo=True``; each is idempotent on
    the installed-packages fact, so a converged host plans no change.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
        sudo=True,
    )


def install_caddy_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install Caddy from the Ubuntu archive with ``caddy.packages``.

    The deploy for releases from :data:`UBUNTU_ARCHIVE_MAJOR` up, whose universe
    component carries ``caddy``. A single ``apt-get install caddy`` request,
    refreshing indexes so the archive package resolves; idempotent once
    installed, hence no-op on a converged host.
    """
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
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
    on the parsed line through ``AptSources``, the install on the package fact
    with ``update=True`` refreshing the index the new repository joined), so a
    converged host plans nothing. Every one writes root-owned APT state, hence
    ``sudo=True``.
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
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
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


# The fact-free provisioning deploys -- package manager and escalator per
# inventory family. ``caddy.packages`` serves Ubuntu and RedHat (it picks apt or
# dnf itself) and only Alpine bypasses it for the apk; RedHat leads with EPEL.
# Ubuntu is absent: its deploy depends on the gathered release, so
# :func:`provision_caddy` splits that family by :data:`UBUNTU_ARCHIVE_MAJOR`.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": install_caddy_redhat,
    "Alpine": install_caddy_alpine,
}


async def provision_caddy(inventory: list[dict[str, Any]]) -> None:
    """Install the ``caddy`` binary on every host of the three supported families.

    The shared prerequisite the config/validate/service examples await before
    their own logic. The Ubuntu entries are gathered through
    ``LinuxDistribution`` first and driven by the archive or the
    vendor-repository deploy according to their release major; the remaining
    families run their own deploy from :data:`PROVISIONERS`, so no host is
    contacted by a package manager it does not have and an entry of an unknown
    family is skipped entirely. Each ``run`` owns and closes its hosts; the
    fact gather closes its own in a ``finally``. Returns nothing and prints
    nothing -- it is a pure helper; the caller (an example's ``main`` or this
    module's) owns the output.

    An unreachable host or a rejected escalation raises ``HostConnectionError``
    / ``PrivilegeError``; a failing package transaction, key install or
    repository write raises ``CommandError`` naming the host and the command.
    """
    ubuntu_entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if ubuntu_entries:
        hosts = [Host.from_inventory(entry) for entry in ubuntu_entries]
        try:
            distributions = await gather_fact(hosts, LinuxDistribution)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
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

    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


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

    provisioned = False
    for family in ("Ubuntu", *PROVISIONERS):
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if not hosts:
            continue
        provisioned = True
        print(f"== Provisioning caddy on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_caddy(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== caddy ready (sudo caddy version runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
