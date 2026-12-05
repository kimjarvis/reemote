# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the uv package manager on the demo hosts before the uv examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script in this directory: the reemote ``uv`` module
drives the ``uv`` tool and deliberately does not install it, and the module drops
pyinfra's ``requires_command`` gating, so — because each fact command is bare (or,
for ``Info`` and ``Pythons``, a chain anchored on a ``uv`` command) — a host
without uv exits 127 and the gather raises ``CommandNotFoundError``. The module
reports a missing tool as an error on purpose; this helper makes the error go
away by installing the tool, so the examples demonstrate the real
``uv pip list --format json`` reading path.

Provisioning is the reemote equivalent of one shell command per family::

    sudo snap install astral-uv --classic    # Ubuntu, RedHat
    doas apk add uv                          # Alpine

with a snapd bring-up ahead of the snap on Enterprise Linux, since a bare
EL9/EL10 host ships no snap client::

    sudo dnf -y install epel-release         # RedHat, before the snap
    sudo dnf -y install snapd                # RedHat, before the snap
    sudo systemctl enable --now snapd snapd.socket   # RedHat
    sudo ln -s /var/lib/snapd/snap /snap             # RedHat
    sudo sh -c 'printf ... > /usr/sbin/uv'           # RedHat PATH wrapper

Each install is a real operation: ``install_uv_snap`` yields a ``snap.package``
request (``packages=UV_SNAPS``, ``classic=True``, ``sudo=True``) and
``install_uv_apk`` an ``apk.packages`` request (``packages=UV_PACKAGES``,
``doas=True``), driven by ``run`` over the default ``Host.from_inventory``
factory, so they install over the real SSH transport and are idempotent on their
manager's own fact -- a host that already has uv plans no change and sends
nothing. On RedHat, :func:`install_snapd_dnf` first installs the EPEL
``snapd`` RPM (``epel-release`` then ``snapd``, the same two-step the ``lxd`` and
``ufw`` examples use, since a bare EL host enables neither) and an elevated
:data:`SNAP_SETUP_COMMAND` action enables the units, links ``/snap`` and drops a
``/usr/sbin/uv`` exec wrapper into sudo's ``secure_path`` -- the snap's own
binary lives in ``/var/lib/snapd/snap/bin``, outside that path. The Snap Store
publishes Astral's official uv build as ``astral-uv`` with classic confinement,
which is what puts the binary on the PATH (``/snap/bin/uv`` on Ubuntu,
``/var/lib/snapd/snap/bin/uv`` behind the wrapper on Enterprise Linux). Neither
Ubuntu's noble nor Enterprise Linux's apt or dnf suites carry a ``uv`` package at
all, which is why the snap stands in for them. Alpine needs no store: its
community repository ships ``uv`` directly (the demo host resolves 0.11.19-r2, an
apk that installs ``/usr/bin/uv``).

The three deploys carry no ``when`` guard -- the family is selected *before* the
deploy runs, because each half needs its own package manager and its own
escalator. ``provision_uv`` groups the inventory by ``family`` and drives only the
matching deploy, so a host is contacted exactly once and by the manager that
exists on it. Elevation differs the same way: the snap writes root-owned system
state that ``sudo`` reaches, while the Alpine host has no ``sudo`` installed at
all -- ``sudo apk add`` would die with ``sh: sudo: not found`` before reaching
``apk`` -- so its request is flagged ``doas=True`` and the driver runs the
passwordless ``doas -n`` its ``/etc/doas.conf`` allows.

Note what uv does and does not do once installed: it puts the ``uv`` executable
on the PATH and nothing else. There is no project or virtualenv to create; the
fact honestly reports whatever environment ``uv pip list`` resolves on the
connecting user's account -- a discovered ``.venv`` or the fallback interpreter,
which is ``/usr`` on all three families -- so a bare host's answer is that
fallback environment's own package listing, possibly the empty ``[]`` for an
environment with nothing installed, exactly pyinfra's ``default = dict`` in
reemote's list shape.

The module is importable (``from provision_uv import provision_uv``) and also
runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/uv/provision_uv.py

The basename is deliberately ``provision_uv.py`` rather than ``install.py``
or ``provision.py``: the flatpak, gem, lxd, go, cargo, rustup and server
example directories already own those module names, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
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
    Shell,
    apk,
    dnf,
    gather_action,
    op,
    run,
    snap,
    validate_inventory,
)

# The one Snap Store publication that puts ``uv`` (the package manager and
# every uv fact command's only dependency) on the PATH on both snap-equipped
# families. Astral ships it as ``astral-uv`` with classic confinement. A
# module-level tuple, so the request kwargs stay hashable and identical in the
# prepare and apply phases.
UV_SNAPS = ("astral-uv",)

# The Alpine community apk that owns ``/usr/bin/uv`` -- the same tool, from the
# distribution's own repository instead of the Snap Store. A module-level tuple
# for the same hashability reason.
UV_PACKAGES = ("uv",)

# The EPEL repository-release package and the ``snapd`` client it supplies,
# installed on Enterprise Linux before the uv snap, since a bare EL9/EL10 host
# enables neither the repository nor ships the client. Module-level tuples for
# the hashability reason.
EPEL_PACKAGES = ("epel-release",)
SNAPD_PACKAGES = ("snapd",)

# Where the snapd RPM puts its snaps' application binaries -- outside sudo's
# ``secure_path`` on Enterprise Linux, which is why the ``uv`` wrapper below
# exists.
SNAP_BIN_DIR = "/var/lib/snapd/snap/bin"

# The RedHat snapd bring-up in one elevated shell so a single round-trip does
# every job and ``set -e`` reports the first failure: enable the disabled
# units, link ``/snap`` to ``/var/lib/snapd/snap``, and drop an ``exec`` wrapper
# for ``uv`` into ``/usr/sbin`` (inside sudo's ``secure_path``) pointing at the
# snap's own binary. Each step is self-guarding so a re-run is a no-op; a
# renamed symlink does not work, because the snap dispatcher keys on the
# invoked name.
SNAP_SETUP_COMMAND = (
    "sh -c 'set -e; "
    "systemctl enable --now snapd snapd.socket; "
    "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap; "
    '[ -x "/usr/sbin/uv" ] || printf "%s\\n" "#!/bin/sh" '
    f'"exec {SNAP_BIN_DIR}/uv \\"\\$@\\"" > /usr/sbin/uv; '
    "chmod 755 /usr/sbin/uv'"
)


def install_uv_snap(host: Host) -> Generator[OperationRequest]:
    """Install the uv snap with ``snap.package``.

    The Ubuntu and RedHat half of the step: ``snap.package`` is idempotent on the
    ``SnapPackages`` fact, so a host already carrying ``astral-uv`` plans no
    change. Installing writes system state, so the request is flagged
    ``sudo=True`` and the driver elevates the rendered
    ``snap install astral-uv --classic``. A branch-free deploy yielding one
    request, so the sequence is identical in the prepare and apply phases.
    """
    yield op(
        snap.package,
        name="Install uv",
        packages=UV_SNAPS,
        classic=True,
        sudo=True,
    )


def install_uv_apk(host: Host) -> Generator[OperationRequest]:
    """Install uv with ``apk.packages``.

    Alpine's half of the step asks for the ``uv`` apk its community repository
    ships, and ``apk.packages`` is idempotent on ``ApkInstalledPackages``. The
    request is flagged ``doas=True`` rather than ``sudo=True``: the Alpine host
    has no ``sudo``, and the driver runs the passwordless ``doas -n apk add uv``
    that its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install uv",
        packages=UV_PACKAGES,
        doas=True,
    )


def install_snapd_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL and install the snap client -- the RedHat pre-snap step.

    A branch-free deploy yielding two ``dnf.packages`` requests in order: the
    ``snapd`` RPM lives in EPEL, which a bare EL9/EL10 host does not enable, so
    ``epel-release`` is installed first and only then ``snapd``, which the
    now-enabled repository supplies; the separate requests let the second
    ``dnf`` run read the repository file the first installed. Each is idempotent
    on the installed-packages fact, and both write the root-owned rpm database,
    hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install snapd",
        packages=SNAPD_PACKAGES,
        sudo=True,
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here. An action's
    exit status is data, so a non-zero result is raised as a ``CommandError``
    naming the host and the elevated command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command, sudo=True)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"sudo {command}",
                result["exit_status"],
                result["stderr"],
            )


# Each inventory family's uv-provisioning deploy -- its package manager, its
# uv-providing package and its escalator, frozen into one request each. The two
# snap families share the deploy; only Alpine swaps the apk for it. RedHat runs
# a snapd bring-up (:func:`install_snapd_dnf` + :data:`SNAP_SETUP_COMMAND`)
# ahead of this deploy -- see :func:`provision_uv`.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_uv_snap,
    "RedHat": install_uv_snap,
    "Alpine": install_uv_apk,
}


async def provision_uv(inventory: list[dict[str, Any]]) -> None:
    """Install uv on every host of the three supported families.

    The shared prerequisite the uv examples await before their own logic. One
    ``run`` per family, driven by that family's deploy from :data:`PROVISIONERS`:
    the inventory is grouped by ``family`` first, so no host is contacted by a
    package manager it does not have, and an entry of an unknown family is left
    alone entirely. On RedHat the snap family needs snapd first, so that group
    runs three barriers in order -- the EPEL ``snapd`` install, the elevated
    snap bring-up (:data:`SNAP_SETUP_COMMAND`), then the uv snap -- because an
    action cannot run inside a deploy. Returns nothing and prints nothing -- it
    is a pure helper; the caller (an example's ``main`` or this module's) owns
    the output.

    Each ``run`` drives its deploy to completion over the real SSH transport and
    closes the hosts it opened. An unreachable host or a rejected escalation
    raises ``HostConnectionError`` / ``PrivilegeError``; a failed install raises
    ``CommandError`` naming the host and the package command. With no host of a
    family in the inventory that family's step is skipped.
    """
    # RedHat: bring snapd up from EPEL before the uv snap can install.
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if redhat:
        await run(redhat, install_snapd_dnf)
        await _run_shell(redhat, SNAP_SETUP_COMMAND)

    # Ubuntu (ships snapd) and Alpine: the uv package itself, one run per family.
    for family, deploy in PROVISIONERS.items():
        if family == "RedHat":
            continue
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)

    # RedHat: now the snap client is on PATH, the uv snap installs.
    if redhat:
        await run(redhat, install_uv_snap)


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
        print(f"== Provisioning uv on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_uv(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== uv ready (uv pip list runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
