# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision a MySQL server on the RedHat demo hosts before the mysql examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/mysql/``: the
reemote ``mysql`` module drives the ``mysql``/``mysqldump`` clients against a
running server and deliberately does not install one, so on a host with no
MySQL at all every fact read and every operation the examples send fails
before doing anything (a bare ``mysql`` command exits 127, and the ``sudo``
socket connections have no server to accept them). This module makes the
RedHat half of the shared inventory runnable.

Provisioning is the reemote equivalent of two shell commands::

    sudo dnf -y install mysql-server       # RedHat
    sudo systemctl enable --now mysqld     # RedHat

Both are real operations: the deploy yields a ``dnf.packages`` request
(``packages=REDHAT_MYSQL_PACKAGES``, elevated, idempotent on the installed-
packages fact) and then a ``systemd.service`` request bringing the ``mysqld``
unit up and on at boot (idempotent on the systemd facts). Enterprise Linux
ships the server as ``mysql-server`` in AppStream; the RPM pulls the ``mysql``
client with it, and a fresh install initializes the data directory on first
start and authenticates ``root@localhost`` through ``auth_socket`` -- exactly
the no-password socket login every mysql example rides.

The Ubuntu half is deliberately absent from :data:`PROVISIONERS`: the demo
Ubuntu host already runs MySQL 8.4.10 as a snap with a live server whose
``root@localhost`` account uses ``auth_socket``, and installing the deb
alongside the running snap would collide with it on the socket and port. So
``provision_mysql`` filters the inventory by ``family`` and contacts only the
RedHat hosts -- Ubuntu entries are never materialized or connected, and the
examples' ``"Alpine"`` skip guard means the Alpine host is out of scope for
this module family entirely.

The module is importable (``from provision_mysql import provision_mysql``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/mysql/provision_mysql.py

The basename is deliberately ``provision_mysql.py`` rather than ``install.py``
or ``provision.py``: the flatpak, gem, lxd, go, server and cargo example
directories already own those module names, and the offline example harness
imports every example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper.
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
    dnf,
    op,
    run,
    systemd,
    validate_inventory,
)

# The Enterprise Linux RPM that owns both the ``mysqld`` server and the
# ``mysql`` client the module's commands run. A module-level tuple, so the
# request kwargs stay hashable and identical in the prepare and apply phases.
REDHAT_MYSQL_PACKAGES = ("mysql-server",)

# The unit name the mysql-server RPM installs on Enterprise Linux (the
# Debian-family unit is ``mysql``, but that family provisions itself).
REDHAT_MYSQL_UNIT = "mysqld"


def install_mysql_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the MySQL server and bring its ``mysqld`` unit up.

    A branch-free deploy yielding two requests, so the sequence is identical in
    the prepare and apply phases. ``dnf.packages`` is idempotent on the
    installed-packages fact and ``systemd.service`` on the unit's state, so a
    host that already runs the server plans no change and sends nothing.
    Both steps write root-owned state -- the rpm database, then the service
    manager and the data directory's first start -- so both requests are
    flagged ``sudo=True`` and the driver elevates them.
    """
    yield op(
        dnf.packages,
        name="Install mysql-server",
        packages=REDHAT_MYSQL_PACKAGES,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Ensure mysqld running and enabled",
        service=REDHAT_MYSQL_UNIT,
        running=True,
        enabled=True,
        sudo=True,
    )


# Each inventory family's provisioning deploy. Only RedHat needs one: the
# demo Ubuntu host already runs a MySQL server (see the module docstring), and
# the mysql examples skip the Alpine family outright.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": install_mysql_dnf,
}


async def provision_mysql(inventory: list[dict[str, Any]]) -> None:
    """Install and start MySQL on every RedHat host of the inventory.

    The shared prerequisite every mysql example awaits before its own logic.
    One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a provisioning step it does not need -- Ubuntu and
    Alpine entries are left alone entirely. Returns nothing and prints
    nothing -- it is a pure helper; the caller (an example's ``main`` or this
    module's) owns the output.

    Each ``run`` drives its deploy to completion over the real SSH transport
    and closes the hosts it opened. An unreachable host or a rejected
    escalation raises ``HostConnectionError`` / ``PrivilegeError``; a failed
    install or service start raises ``CommandError`` naming the host and the
    dnf or systemctl command. With no RedHat host in the inventory this is a
    no-op.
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
        print(f"== Provisioning mysql on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print("\n== No host in the 'RedHat' family; nothing to provision ==")
        return

    try:
        await provision_mysql(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== mysql ready (sudo mysql -Be 'SELECT 1' runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
