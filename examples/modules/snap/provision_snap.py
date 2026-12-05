# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the snap client on the RedHat demo hosts before the snap examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/snap/``: Ubuntu
ships ``snapd`` in its base image -- the demo host boots with the client, the
service and the socket already in place -- while Enterprise Linux ships neither,
so on a RedHat host with no snapd every fact read and every operation the
examples send would fail before doing anything (a bare ``snap`` command exits
127, and the facts' ``2>/dev/null || true`` guard would answer ``None``/``[]``
instead). This module makes the RedHat half of the shared inventory runnable.

Provisioning is the reemote equivalent of four shell commands::

    sudo dnf -y install epel-release               # RedHat
    sudo dnf -y install snapd                        # RedHat
    sudo systemctl enable --now snapd snapd.socket   # RedHat
    sudo ln -s /var/lib/snapd/snap /snap             # RedHat

The first two are real operations: the deploy yields a ``dnf.packages`` request
for ``epel-release`` and then one for ``snapd`` (each ``packages`` set to the
names above, ``sudo=True``), driven by ``run`` over the default
``Host.from_inventory`` factory, so they install over the real SSH transport and
are idempotent on the installed-packages fact -- a host that already has snapd
plans no change and sends nothing. The ``snapd`` RPM lives in EPEL, not in the
Enterprise Linux base repositories, and a bare EL9/EL10 host ships neither, so
the helper enables the repository itself (the same two-step the ``ufw`` examples
use) rather than assuming ``epel-release`` is already present.

The other two commands are what that RPM leaves to the operator, so they ride a
single elevated ``Shell`` *action* through :data:`SNAP_SETUP_COMMAND`:
``snapd.service`` and ``snapd.socket`` ship disabled, and the RPM creates no
``/snap`` -- the directory every snap's internal paths assume, which is only a
symlink to ``/var/lib/snapd/snap``. Each step is self-guarding, so a re-run
sends nothing that changes the host: ``enable --now`` is a no-op on units that
are already enabled and running, and ``[ -L /snap ] ||`` leaves an existing
symlink alone. Unlike the application binaries the ``lxd`` examples wrap, the
client needs no PATH help here: the RPM installs ``/usr/bin/snap``, which
Enterprise Linux sudo's ``secure_path`` does carry, so the examples'
``sudo=True`` requests find the tool.

Actions act immediately and cannot run inside a deploy (prepare must never
send, and the generator is re-invoked per phase), so ``provision_snap`` awaits
the ``dnf.packages`` deploy barrier to completion and only then fans the shell
bring-up out.

The Ubuntu half is deliberately absent from :data:`PROVISIONERS`: the demo
Ubuntu host ships snapd out of the box -- its snaps are what these examples read
and install -- so there is nothing for an apt request to change there.
``provision_snap`` therefore filters the inventory by ``family`` and contacts
only the RedHat hosts; Ubuntu entries are never materialized or connected, and
the examples' ``"Alpine"`` skip guard means the Alpine host is out of scope for
this module entirely (snap has no Alpine package at all).

The module is importable (``from provision_snap import provision_snap``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/snap/provision_snap.py

The basename is deliberately ``provision_snap.py`` rather than ``install.py`` or
``provision.py``: the flatpak, server, gem, lxd, go, cargo, npm and mysql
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
    dnf,
    gather_action,
    op,
    run,
    validate_inventory,
)

# The EPEL repository-release package, enabled on Enterprise Linux before
# ``snapd`` so the client resolves there on a bare EL9/EL10 host. A module-level
# tuple, so the request kwargs stay hashable and identical across deploy phases.
EPEL_PACKAGES = ("epel-release",)

# The EPEL package that puts the ``snap`` client the whole module drives on the
# PATH. A module-level tuple, so the request kwargs stay hashable and identical
# in the prepare and apply phases.
SNAPD_PACKAGES = ("snapd",)

# The bring-up the snapd RPM leaves to the operator, in one elevated shell so a
# single round-trip does both jobs and ``set -e`` reports the first failure. The
# units ship disabled and ``/snap`` is not linked by the package; each step is
# self-guarding, so a re-run changes nothing. systemctl and ln are system tools
# inside sudo's ``secure_path``.
SNAP_SETUP_COMMAND = (
    "sh -c 'set -e; "
    "systemctl enable --now snapd snapd.socket; "
    "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap'"
)


def install_snapd_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL and install the snap client with ``dnf.packages``.

    A branch-free deploy yielding two requests in order, so the sequence is
    identical in the prepare and apply phases. The ``snapd`` RPM lives in EPEL,
    which a bare EL9/EL10 host does not enable out of the box, so the deploy
    installs ``epel-release`` first and only then ``snapd``, which the now-
    enabled repository supplies; the separate requests let the second ``dnf``
    run read the repository file the first installed. Each is idempotent on the
    installed-packages fact: a host already carrying both plans no change. The
    transaction writes the root-owned rpm database, hence ``sudo=True``, and the
    elevated read of the metadata is what a host carrying third-party
    repositories needs.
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


# Each inventory family's provisioning deploy. Only RedHat needs one: Ubuntu
# ships snapd in its base image (see the module docstring), and the snap
# examples skip the Alpine family outright, where snap is not packaged.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": install_snapd_dnf,
}


async def provision_snap(inventory: list[dict[str, Any]]) -> None:
    """Install and start snapd on every RedHat host of the inventory.

    The shared prerequisite every snap example awaits before its own logic. One
    ``run`` per family, driven by that family's deploy from :data:`PROVISIONERS`,
    followed by the elevated shell bring-up: the inventory is grouped by
    ``family`` first, so no host is contacted by a provisioning step it does not
    need -- Ubuntu and Alpine entries are left alone entirely. Returns nothing
    and prints nothing -- it is a pure helper; the caller (an example's ``main``
    or this module's) owns the output.

    Both barriers run in order over the same RedHat group: the ``dnf.packages``
    deploy, then the ``Shell`` action. The action runs only after the deploy
    barrier, because an action cannot run inside a deploy, and it re-connects
    (the deploy closed its hosts) with freshly built ones it closes again.

    A non-zero shell exit is raised as a ``CommandError`` naming the host; an
    unreachable host or a rejected sudo credential raises ``HostConnectionError``
    / ``PrivilegeError`` from either step. With no RedHat host in the inventory
    this is a no-op.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue

        # 1. Install the client. ``run`` owns and closes the hosts it builds.
        await run(entries, deploy)

        # 2. Bring it up. ``gather_action`` re-connects and closes them again.
        hosts = [Host.from_inventory(entry) for entry in entries]
        results = await gather_action(
            hosts, Shell, command=SNAP_SETUP_COMMAND, sudo=True
        )
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    f"sudo {SNAP_SETUP_COMMAND}",
                    result["exit_status"],
                    result["stderr"],
                )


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
        print(f"== Provisioning snapd on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print("\n== No host in the 'RedHat' family; nothing to provision ==")
        return

    try:
        await provision_snap(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== snap ready (sudo snap list runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
