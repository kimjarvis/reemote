# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision a MySQL server on the Ubuntu and RedHat demo hosts before the mysql examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/mysql/``: the
reemote ``mysql`` module drives the ``mysql``/``mysqldump`` clients against a
running server and deliberately does not install one, so on a host with no
MySQL at all every fact read and every operation the examples send fails
before doing anything (a bare ``mysql`` command exits 127, and the ``sudo``
socket connections have no server to accept them). This module makes both
halves of the shared inventory that the mysql examples run on runnable.

Provisioning is the reemote equivalent of five shell commands::

    sudo apt-get install -y mysql-server mysql-client  # Ubuntu
    sudo systemctl enable --now mysql                  # Ubuntu
    sudo dnf -y install mysql-server                   # RedHat, EL9
    sudo dnf -y install mysql8.4-server                # RedHat, EL10
    sudo systemctl enable --now mysqld                 # RedHat

Every step is a real operation: each family's deploy yields its package
manager's ``*.packages`` request (``packages`` set to the names above,
elevated, idempotent on that manager's installed-packages fact) and then a
``systemd.service`` request bringing that family's unit up and on at boot
(idempotent on the systemd facts). Enterprise Linux ships the server in
AppStream and the RPM pulls the ``mysql`` client with it, but the package was
renamed across the major boundary -- ``mysql-server`` on EL9 and earlier,
``mysql8.4-server`` on EL10 -- so the RedHat half is dispatched on the
distro's major version (``host.family`` alone cannot tell the two apart).
Either EL name installs the same ``mysqld`` unit, and Debian/Ubuntu splits the
two names -- ``mysql-server`` is the daemon and ``mysql-client`` owns the
``mysql`` binary -- so the apt half asks for both.
Either way a fresh install initializes the data directory on first start, and
every mysql example's ``sudo=True`` request connects as the OS ``root`` through
the unix socket without a password. The Enterprise Linux 10 RPM authenticates
``root@localhost`` with ``caching_sha2_password`` and does not register the
``auth_socket`` plugin, so the fixture account below -- which authenticates
through ``auth_socket`` -- is only creatable once that plugin is installed;
:func:`ensure_mysql_fixture` installs it first.

The Ubuntu half provisions through the distro deb: the demo host's MySQL snap is
gone (no ``mysql``/``mysqldump`` on its PATH, no ``mysql`` entry in ``snap list``,
no ``/var/run/mysqld``), so the earlier "the host already runs a snap server"
prerequisite no longer holds and the helper installs what the examples need.
Where a MySQL snap *is* present and running, its socket and port collide with the
deb's daemon, so such a host must remove the snap before provisioning.

The ``"Alpine"`` family stays absent from :data:`PROVISIONERS`: the mysql examples
guard themselves to Ubuntu and RedHat (``is_mysql_host``), so an Alpine entry is
never asked to run a ``mysql`` command and needs no server installed;
``provision_mysql`` filters the inventory by ``family`` and contacts no host of a
family it does not know.

After the server is up, :func:`ensure_mysql_fixture` loads the ``auth_socket``
plugin (the EL10 RPM ships it unregistered, so the account below -- and every
example that follows -- fails ``ERROR 1524: Plugin 'auth_socket' is not loaded``
until it is installed) and then installs the small demo schema the namespace
shares -- the ``shop`` database, its ``orders`` table, the ``shop_app`` account
and the ``shop_readonly`` role. Those objects are what
``mysql_index.py``, ``mysql_optimize.py``, ``mysql_privileges.py``,
``mysql_role.py`` and ``mysql_load.py`` act on, and each of them sorts *before*
the ``mysql_database.py`` / ``mysql_table.py`` / ``mysql_user.py`` scripts that
demonstrate creating them, so a single script run on a fresh server died on
``Table 'shop.orders' doesn't exist`` or ``ERROR 1410`` (granting to an account
that was never created). The fixture is built from the same fact-gated
operations, with the same column definitions ``mysql_table.py`` asks for, so a
converged host plans no change anywhere and the demonstrated operation still
converges on its own.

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
    apt,
    dnf,
    gather_fact,
    mysql,
    op,
    run,
    server,
    systemd,
    validate_inventory,
)

# The Ubuntu pair that gives the examples a server and the client its commands
# run: the deb names split the daemon from the ``mysql`` binary, unlike the
# Enterprise Linux RPM. Module-level tuples, so the request kwargs stay
# hashable and identical in the prepare and apply phases.
UBUNTU_MYSQL_PACKAGES = ("mysql-server", "mysql-client")

# The unit the mysql-server deb installs on Debian/Ubuntu; Enterprise Linux
# calls the same daemon ``mysqld``.
UBUNTU_MYSQL_UNIT = "mysql"

# The Enterprise Linux RPM that owns both the ``mysqld`` server and the
# ``mysql`` client the module's commands run. A module-level tuple, so the
# request kwargs stay hashable and identical in the prepare and apply phases.
# This is the EL9-and-earlier name.
REDHAT_MYSQL_PACKAGES = ("mysql-server",)

# The same server under its Enterprise Linux 10 name: EL10 dropped
# ``mysql-server`` and ships the versioned ``mysql8.4-server`` in AppStream,
# which installs the identical ``mysqld`` unit and client. Chosen per distro
# major in :func:`provision_mysql`. A module-level tuple for the same
# hashability reason as the name above.
REDHAT_MYSQL_PACKAGES_EL10 = ("mysql8.4-server",)

# The unit name the mysql-server RPM installs on Enterprise Linux (the
# Debian-family unit is ``mysql``, and that family provisions itself too).
REDHAT_MYSQL_UNIT = "mysqld"


def install_mysql_apt(host: Host) -> Generator[OperationRequest]:
    """Install the MySQL server and client with ``apt.packages`` and start ``mysql``.

    The Ubuntu half of the same step: ``apt.packages`` is idempotent on the
    installed-packages fact and ``systemd.service`` on the unit's state, so a
    host that already runs the server plans no change and sends nothing. Both
    steps write root-owned state -- the dpkg database, then the service manager
    and the data directory's first start -- so both requests are flagged
    ``sudo=True``, the escalator this family ships. ``mysql-server``'s postinst
    creates the data directory, and its ``root@localhost`` defaults to
    ``auth_socket``, which is the login every example's ``sudo=True`` request
    rides; ``mysql-client`` owns the ``mysql`` binary the fact reads call.
    """
    yield op(
        apt.packages,
        name="Install mysql-server and mysql-client",
        packages=UBUNTU_MYSQL_PACKAGES,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Ensure mysql running and enabled",
        service=UBUNTU_MYSQL_UNIT,
        running=True,
        enabled=True,
        sudo=True,
    )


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


def install_mysql_dnf_el10(host: Host) -> Generator[OperationRequest]:
    """Install the MySQL server under its Enterprise Linux 10 name, then start it.

    The EL10 twin of :func:`install_mysql_dnf`: two branch-free requests, so
    the prepare and apply sequences are identical, and the same ``mysqld``
    unit is brought up. Only the package name differs -- Enterprise Linux 10
    renamed the AppStream server RPM from ``mysql-server`` to the versioned
    ``mysql8.4-server`` -- while the RPM still owns the ``mysqld`` daemon and
    the ``mysql`` client. Two EL10 differences are handled by
    :func:`ensure_mysql_fixture` rather than this install step:
    ``root@localhost`` defaults to ``caching_sha2_password`` (the examples
    connect as the OS ``root`` over the socket either way), and the
    ``auth_socket`` plugin ships unregistered, so the fixture installs it
    before creating its ``auth_socket`` account. Selected per distro major in
    :func:`provision_mysql`.
    """
    yield op(
        dnf.packages,
        name="Install mysql8.4-server",
        packages=REDHAT_MYSQL_PACKAGES_EL10,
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


def is_mysql_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    The same static read of ``host.family`` the examples use, so the fixture
    deploy below reaches every host the mysql examples can reach and no others.
    """
    return host.family in ("Ubuntu", "RedHat")


# The demo schema the mysql examples share. Module-level constants so every
# request's kwargs stay hashable and identical in the two deploy phases, and the
# column definitions match ``mysql_table.py`` exactly -- otherwise the example's
# own first request would find a drifted table and propose an alteration.
FIXTURE_DATABASE = "shop"
FIXTURE_TABLE = "orders"
FIXTURE_COLUMNS = (
    "id INT PRIMARY KEY AUTO_INCREMENT",
    "total DECIMAL(10,2) NOT NULL",
)
FIXTURE_USER = "shop_app"
FIXTURE_ROLE = "shop_readonly"

# The authentication plugin the ``shop_app`` fixture account rides. Enterprise
# Linux 10's ``mysql8.4-server`` ships ``auth_socket`` as a library under the
# server's plugin directory but neither loads it at start nor lists it in
# ``mysql.plugin``, so ``CREATE USER ... IDENTIFIED WITH auth_socket`` fails with
# ``ERROR 1524: Plugin 'auth_socket' is not loaded`` until it is installed. The
# soname is the basename only -- MySQL resolves it against the server's
# ``plugin_dir``. Module-level constants so the request kwargs stay hashable and
# identical in the prepare and apply phases.
AUTH_SOCKET_PLUGIN = "auth_socket"
AUTH_SOCKET_SONAME = "auth_socket.so"


def ensure_mysql_fixture(host: Host) -> Generator[OperationRequest]:
    """Load the ``auth_socket`` plugin, then create the schema and accounts.

    A branch-free deploy of five requests, in the order the server needs them:
    the ``auth_socket`` plugin before the ``shop_app`` account that authenticates
    through it, the database before the table inside it, and the ``shop_app``
    account before ``mysql.role`` grants that account a membership (MySQL 8
    refuses ``GRANT ... TO`` for a nonexistent user with ``ERROR 1410``). The
    plugin load is the EL10 gap: ``mysql8.4-server`` ships ``auth_socket`` as a
    library it has not loaded or registered, so without it the ``shop_app``
    request -- and every mysql example -- dies on ``ERROR 1524: Plugin
    'auth_socket' is not loaded``; ``mysql.plugin`` runs ``INSTALL PLUGIN
    auth_socket SONAME 'auth_socket.so'`` (persisted in ``mysql.plugin`` across
    restarts) to clear the whole namespace. Every request is idempotent on its
    own fact -- ``mysql.plugin`` on ``MysqlPlugins``, ``mysql.database`` on
    ``MysqlDatabases``, ``mysql.table`` on ``MysqlTables``, ``mysql.user`` on
    ``MysqlUsers``, ``mysql.role`` on the role/membership reads -- so a host that
    already carries the plugin and schema (the Ubuntu deb loads ``auth_socket``
    by default) sends nothing. Each rides ``sudo=True`` under root's socket
    authentication, exactly as the examples that use the schema do.
    """
    yield op(
        mysql.plugin,
        name="Load the auth_socket plugin",
        plugin=AUTH_SOCKET_PLUGIN,
        soname=AUTH_SOCKET_SONAME,
        sudo=True,
        when=is_mysql_host,
    )
    yield op(
        mysql.database,
        name="Ensure the shop database",
        database=FIXTURE_DATABASE,
        sudo=True,
        when=is_mysql_host,
    )
    yield op(
        mysql.table,
        name="Ensure the shop.orders table",
        database=FIXTURE_DATABASE,
        table=FIXTURE_TABLE,
        columns=FIXTURE_COLUMNS,
        engine="InnoDB",
        charset="utf8mb4",
        comment="Customer orders",
        sudo=True,
        when=is_mysql_host,
    )
    yield op(
        mysql.user,
        name="Ensure the shop_app account",
        user=FIXTURE_USER,
        user_hostname="localhost",
        auth_plugin="auth_socket",
        max_connections=20,
        sudo=True,
        when=is_mysql_host,
    )
    yield op(
        mysql.role,
        name="Ensure the shop_readonly role",
        role=FIXTURE_ROLE,
        members=(f"{FIXTURE_USER}@localhost",),
        sudo=True,
        when=is_mysql_host,
    )


# Each inventory family's provisioning deploy -- its package manager, its server
# packages and its unit name. Only the two families the mysql examples run on
# have an entry; the Alpine family is skipped by their own guard.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_mysql_apt,
    "RedHat": install_mysql_dnf,
}


async def _split_redhat_by_major(
    entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split RedHat inventory entries into ``(el10, el9)`` by distro major.

    ``host.family`` is static inventory data and reads the same ``"RedHat"`` on
    EL9 and EL10, so the server package rename is only visible through a fact.
    ``server.LinuxDistribution`` is gathered once across the entries -- the
    hosts are built and closed here, since ``provision_mysql`` runs its own
    ``run`` passes against the inventory afterwards -- and every entry whose
    ``major`` parses to ten or higher lands in the first list. A host whose
    major is missing or unparseable falls into the EL9 list, keeping the
    historically correct ``mysql-server`` name.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    el10: list[dict[str, Any]] = []
    el9: list[dict[str, Any]] = []
    for entry in entries:
        major = (distros.get(entry["host"]) or {}).get("major")
        try:
            is_el10 = major is not None and int(major) >= 10
        except (TypeError, ValueError):
            is_el10 = False
        (el10 if is_el10 else el9).append(entry)
    return el10, el9


async def provision_mysql(inventory: list[dict[str, Any]]) -> None:
    """Install, start and seed MySQL on every Ubuntu and RedHat host of the inventory.

    The shared prerequisite every mysql example awaits before its own logic.
    The inventory is grouped by ``family`` first, so no host is contacted by a
    provisioning step it does not need -- Alpine entries are left alone
    entirely. Ubuntu runs its one ``run`` from :data:`PROVISIONERS`; RedHat is
    split by distro major through :func:`_split_redhat_by_major` and gets one
    ``run`` per group, so EL9 hosts install ``mysql-server`` and EL10 hosts the
    renamed ``mysql8.4-server``. One further ``run`` over the hosts that were
    just provisioned applies :func:`ensure_mysql_fixture`, the demo schema
    several examples read but none of the earlier-sorting scripts creates.
    Returns nothing and prints nothing -- it is a pure helper; the caller (an
    example's ``main`` or this module's) owns the output.

    Each ``run`` drives its deploy to completion over the real SSH transport
    and closes the hosts it opened. An unreachable host or a rejected
    escalation raises ``HostConnectionError`` / ``PrivilegeError``; a failed
    install, service start or fixture statement raises ``CommandError`` naming
    the host and the package, systemctl or mysql command. With no host of a
    family in the inventory that family's step is skipped, and with nothing to
    seed the fixture step is skipped too.
    """
    provisioned: list[dict[str, Any]] = []
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        if family == "RedHat":
            # EL10 renamed the server package (mysql-server -> mysql8.4-server);
            # pick the deploy per distro major, which the family cannot express.
            el10, el9 = await _split_redhat_by_major(entries)
            if el9:
                await run(el9, install_mysql_dnf)
                provisioned.extend(el9)
            if el10:
                await run(el10, install_mysql_dnf_el10)
                provisioned.extend(el10)
            continue
        await run(entries, deploy)
        provisioned.extend(entries)

    # The server has to be accepting socket connections before a statement can
    # create the schema, so this runs after every family's install+service pass.
    if provisioned:
        await run(provisioned, ensure_mysql_fixture)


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
        print("\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision ==")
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
