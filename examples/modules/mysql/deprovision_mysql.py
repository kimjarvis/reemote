# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision MySQL (and the demo fixture) after the mysql examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_mysql.py``, walking its two halves back in the opposite order::

    DROP ROLE shop_readonly; DROP USER shop_app@localhost;
    DROP DATABASE shop;                       # takes shop.orders with it
    UNINSTALL PLUGIN auth_socket              # RedHat hosts only
    sudo systemctl stop mysql  && sudo systemctl disable mysql    # Ubuntu
    sudo systemctl stop mysqld && sudo systemctl disable mysqld   # RedHat
    sudo apt-get purge -y mysql-server mysql-client mysql-*...    # Ubuntu
    sudo dnf -y remove mysql mysql-server mysql8.4-server         # RedHat
    sudo rm -rf /var/lib/mysql                # RedHat, guarded leftover

The catalog fixture goes first, while the server is still accepting root's
socket connections -- one branch-free deploy whose four requests run in yield
order: ``mysql.role`` with ``present=False`` revokes the membership and drops
the role (MySQL refuses ``DROP USER`` for an account still holding a granted
role), ``mysql.user`` drops ``shop_app@localhost``, ``mysql.database`` drops
``shop`` -- which cascades the ``orders`` table -- and ``mysql.plugin``
uninstalls ``auth_socket``. Every request is fact-gated on the same reads the
fixture creation used, so a host whose examples already dropped an object (or
that never got the fixture) sends nothing for it. The plugin half carries
``when`` set to the RedHat family only: the Ubuntu deb loads ``auth_socket``
by default -- the provisioner's install request was a no-op there -- so
uninstalling it on Ubuntu would drop below the pre-provision state instead of
returning to it, while the Enterprise Linux RPM registered it only through the
fixture.

Then the unit: one deploy serves both families, picking ``mysql`` or
``mysqld`` from the static ``host.family``, ``running=False`` and
``enabled=False`` -- the mirror of the install deploys' start step. Then the
packages: Ubuntu purges the two named debs through ``apt.packages`` and
follows with a guarded ``dpkg -l 'mysql*'`` sweep that purges the versioned
server/client debs the metapackage pulled in and a named purge would orphan
(``mysql-server-8.0`` etc.) -- the deb postrms take ``/var/lib/mysql`` and the
OS ``mysql`` account with them. RedHat removes the union of both major's
spellings plus the ``mysql`` client RPM in one fact-gated transaction (the
name the host never had sends nothing), then one guarded elevated action
deletes ``/var/lib/mysql``, which the RPM erase leaves behind -- on the Ubuntu
half the sweep already matched every ``mysql*`` name, so no sweep of its own.
Alpine is never contacted: no ``PROVISIONERS`` entry there, none here either.

The module is runnable on its own::

    uv run python examples/modules/mysql/deprovision_mysql.py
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
    apt,
    dnf,
    gather_action,
    mysql,
    op,
    run,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_mysql import (
    AUTH_SOCKET_PLUGIN,
    FIXTURE_DATABASE,
    FIXTURE_ROLE,
    FIXTURE_USER,
    REDHAT_MYSQL_PACKAGES,
    REDHAT_MYSQL_PACKAGES_EL10,
    REDHAT_MYSQL_UNIT,
    UBUNTU_MYSQL_PACKAGES,
    UBUNTU_MYSQL_UNIT,
)

# The union of both Enterprise Linux spellings of the server, plus the client
# RPM each pulls in: the base image has no mysql client, so naming it is part
# of the exact reversal. Names the host never had are fact-gated no-ops.
REDHAT_REMOVED_PACKAGES = (
    "mysql",
    *REDHAT_MYSQL_PACKAGES,
    *REDHAT_MYSQL_PACKAGES_EL10,
)

# The data directory the RPM created on first start and its erase leaves behind
# (the Ubuntu deb's postrm purge does take its half away). Guarded on existing,
# so a never-provisioned host exits 0 having changed nothing.
MYSQLDATA_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/mysql ]; then rm -rf /var/lib/mysql; fi'"
)

# Ubuntu: purge the versioned debs the metapackage brought in. ``dpkg -l`` with
# the glob lists them (and the named meta debs again, harmlessly); the ``ii``
# filter keeps installed rows only, and an empty list skips the purge.
#
# Same non-interactive apt preamble the library's own ``apt.packages`` emits: a
# hand-written ``apt-get`` that may ask a question hangs the teardown on a
# ``postrm`` waiting for stdin (the postgresql twin of this sweep, issue #123).
UBUNTU_MYSQL_SWEEP_COMMAND = (
    "sh -c 'pkgs=$(dpkg -l \"mysql*\" 2>/dev/null | awk \"/^ii/ {print \\$2}\"); "
    "if [ -n \"$pkgs\" ]; then DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" '
    '-o Dpkg::Options::="--force-confold" '
    "purge $pkgs; fi'"
)

# Control-side liveness probe that fronts the fixture teardown: a bare
# ``mysql`` connection attempt exits 127 with no client and 1 with no server,
# so a host the answer skips is either never-provisioned or already torn down
# -- running the catalog deploys against it would die in fact gather rather
# than report a no-op. The exit status is data, never raised here.
SERVER_PROBE_COMMAND = "mysql -Be 'SELECT 1' >/dev/null 2>&1"


def is_redhat(host: Host) -> bool:
    """``when`` guard: static family read, see the plugin note above."""
    return host.family == "RedHat"


def remove_mysql_fixture(host: Host) -> Generator[OperationRequest]:
    """Drop role, user, database and (RedHat only) the plugin, in that order.

    The exact flip of :func:`provision_mysql.ensure_mysql_fixture`: the role
    before the user it holds a grant to, the database ahead of nothing (its
    drop cascades ``shop.orders``), the plugin last because uninstalling it
    with an ``auth_socket`` account still around is what the creation order
    avoided in reverse. Each request is idempotent on its own fact, so objects
    an example already removed plan no statement.
    """
    yield op(
        mysql.role,
        name="Drop the shop_readonly role",
        role=FIXTURE_ROLE,
        present=False,
        sudo=True,
    )
    yield op(
        mysql.user,
        name="Drop the shop_app account",
        user=FIXTURE_USER,
        user_hostname="localhost",
        present=False,
        sudo=True,
    )
    yield op(
        mysql.database,
        name="Drop the shop database",
        database=FIXTURE_DATABASE,
        present=False,
        sudo=True,
    )
    yield op(
        mysql.plugin,
        name="Unload the auth_socket plugin",
        plugin=AUTH_SOCKET_PLUGIN,
        present=False,
        sudo=True,
        when=is_redhat,
    )


def stop_mysql_unit(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the family's unit (``mysql`` on Ubuntu, ``mysqld`` on EL).

    Reads only the static ``host.family``, so both deploy phases plan the same
    request; fact-gated on the unit state like the start step it reverses.
    """
    unit = UBUNTU_MYSQL_UNIT if host.family == "Ubuntu" else REDHAT_MYSQL_UNIT
    yield op(
        systemd.service,
        name=f"Stop and disable {unit}",
        service=unit,
        running=False,
        enabled=False,
        sudo=True,
    )


def remove_mysql_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the two debs the provisioner named."""
    yield op(
        apt.packages,
        name="Remove mysql-server and mysql-client",
        packages=UBUNTU_MYSQL_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_mysql_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: one transaction over both majors' spellings and the client."""
    yield op(
        dnf.packages,
        name="Remove mysql, mysql-server and mysql8.4-server",
        packages=REDHAT_REMOVED_PACKAGES,
        present=False,
        sudo=True,
    )


# Family package teardowns; the shell leftovers run as separate barriers.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_mysql_apt,
    "RedHat": remove_mysql_dnf,
}


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check its exit."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, f"sudo {command}", result["exit_status"], result["stderr"])


async def _live_hosts(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The subset of ``entries`` whose mysql server answers a root socket ping."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=SERVER_PROBE_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    live = {name for name, result in results.items() if result["exit_status"] == 0}
    return [entry for entry in entries if entry["host"] in live]


async def deprovision_mysql(inventory: list[dict[str, Any]]) -> None:
    """Tear the MySQL server and its fixture back down on both families.

    The mirror of ``provision_mysql`` in reverse: catalog objects while the
    server is up -- fronted by the liveness probe, so a host without a
    answering server is skipped instead of failing the fact gather -- then the
    unit down, then the packages, then the leftover data directory. Same error
    contract as the provisioner; families absent from the inventory are
    skipped without being contacted.
    """
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    supported = ubuntu + redhat
    if not supported:
        return

    live = await _live_hosts(supported)
    if live:
        await run(live, remove_mysql_fixture)
    await run(supported, stop_mysql_unit)

    if ubuntu:
        await run(ubuntu, remove_mysql_apt)
        await _run_shell(ubuntu, UBUNTU_MYSQL_SWEEP_COMMAND)
    if redhat:
        await run(redhat, remove_mysql_dnf)
        await _run_shell(redhat, MYSQLDATA_CLEANUP_COMMAND)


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

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in DEPROVISIONERS
    ]
    if not hosts:
        print("\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning mysql on: {', '.join(hosts)} ==")
    try:
        await deprovision_mysql(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== mysql removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
