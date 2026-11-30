# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision GnuPG on the demo hosts before the gpg examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/gpg/``: the
reemote ``gpg`` module drives the ``gpg`` client and deliberately does not
install it (there is no ``requires_command`` gating, so a missing gpg surfaces
as ``CommandNotFoundError`` rather than a silently empty fact), and the Alpine
demo host ships no ``gpg`` at all. Every fact read and every command the gpg
examples send would therefore fail on that host before doing anything, so this
module installs the tooling first -- on every host family the shared inventory
holds, because the gpg examples run on all three of them.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y gnupg        # Ubuntu
    sudo dnf -y install gnupg2           # RedHat
    doas apk add gnupg                   # Alpine

Each is a real operation: the deploy yields its family's ``*.packages`` request
(``packages`` set to that family's name above, elevated), driven by ``run`` over
the default ``Host.from_inventory`` factory, so it installs over the real SSH
transport and is idempotent on that manager's installed-packages fact -- a host
that already has the package plans no change and sends nothing. Every
distribution ships the ``gpg`` client under its own name: Ubuntu's deb is
``gnupg`` (already installed on the demo host, so the request no-ops),
Enterprise Linux's RPM is ``gnupg2`` (part of the base image, which is why the
RedHat hosts answer the gpg examples without a fresh install), and Alpine's apk
is ``gnupg`` -- absent from the demo base, the one host this step really
provisions.

The three deploys carry no ``when`` guard: the family is selected *before* the
deploy runs, because each half needs its own package manager and its own
escalator. ``provision_gpg`` groups the inventory by ``family`` and drives only
the matching deploy, so a host is contacted exactly once and by the manager that
exists on it. Elevation differs the same way: ``apt``/``dnf`` write a root-owned
package database that ``sudo`` reaches, while the Alpine host has no ``sudo``
installed at all -- ``sudo apk add`` would die with ``sh: sudo: not found``
before reaching ``apk`` -- so its request is flagged ``doas=True`` and the driver
runs passwordless ``doas -n``.

The module is importable (``from provision_gpg import provision_gpg``) and also
runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/gpg/provision_gpg.py

The basename is deliberately ``provision_gpg.py`` rather than ``install.py`` or
``provision.py``: other example directories already own those module names, and
the offline example harness imports every example in one process, where a reused
basename would resolve ``from ... import`` against the wrong directory's cached
helper.
"""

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

# The Ubuntu deb that puts ``gpg`` on the PATH. A module-level tuple, so the
# request kwargs stay hashable and identical in the prepare and apply phases.
UBUNTU_GPG_PACKAGES = ("gnupg",)

# The Enterprise Linux RPM that owns ``/usr/bin/gpg`` -- the gnupg2 name the
# distro uses (the base image already carries it for rpm's own signature
# checks, so the request no-ops there).
REDHAT_GPG_PACKAGES = ("gnupg2",)

# The Alpine apk that ships ``/usr/bin/gpg``: the demo base has no gpg at all,
# so this is the package the gpg examples depend on this helper to add.
ALPINE_GPG_PACKAGES = ("gnupg",)


def install_gnupg_apt(host: Host) -> Generator[OperationRequest]:
    """Install the ``gpg`` client with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install gnupg``.
    """
    yield op(
        apt.packages,
        name="Install gnupg",
        packages=UBUNTU_GPG_PACKAGES,
        sudo=True,
    )


def install_gnupg_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the ``gpg`` client with ``dnf.packages``.

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, and the ``gnupg2`` RPM resolves on Enterprise
    Linux (it is normally already in the base, so this plans no change). The
    transaction writes the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install gnupg2",
        packages=REDHAT_GPG_PACKAGES,
        sudo=True,
    )


def install_gnupg_apk(host: Host) -> Generator[OperationRequest]:
    """Install the ``gpg`` client with ``apk.packages``.

    Alpine's half of the step asks for ``gnupg``, the apk that owns
    ``/usr/bin/gpg``; ``apk.packages`` is idempotent on
    ``ApkInstalledPackages``. The request is flagged ``doas=True`` rather than
    ``sudo=True``: the Alpine host has no ``sudo``, and the driver runs the
    passwordless ``doas -n apk add gnupg`` that its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install gnupg",
        packages=ALPINE_GPG_PACKAGES,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager, its
# ``gpg``-providing package and its escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_gnupg_apt,
    "RedHat": install_gnupg_dnf,
    "Alpine": install_gnupg_apk,
}


async def provision_gpg(inventory: list[dict[str, Any]]) -> None:
    """Install GnuPG on every host of the three supported families.

    The shared prerequisite every gpg example awaits before its own logic. One
    ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have, and an entry of an
    unknown family is left alone entirely. Returns nothing and prints nothing --
    it is a pure helper; the caller (an example's ``main`` or this module's)
    owns the output.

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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    provisioned = False
    for family in PROVISIONERS:
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if not hosts:
            continue
        provisioned = True
        print(f"== Provisioning gpg on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_gpg(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== gpg ready (gpg --version runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
