# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision MySQL on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``mysql`` namespace drives the ``mysql``/``mysqldump`` clients
against a server that is already up and deliberately does not install one.
Every fact read and every operation the examples send would fail on a host
with no MySQL at all (a bare ``mysql`` command exits 127, and the ``sudo``
socket connections have no server to accept them), so this script installs,
starts and loads the authentication plugin on Ubuntu and RedHat hosts -- and
removes them again on request.

The other example scripts in this directory assume MySQL is already present on
their hosts and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser` and
:data:`SUPPORTED_FAMILIES` from here. Run this script separately to provision
the hosts before the examples, or deprovision them afterwards.

``--inventory`` (``-i``) is required and must name an existing inventory file.
``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
MySQL; ``--present False`` (``-p False``, also accepted as ``-p=False``)
uninstalls it and returns the hosts to their previous state. This script is
responsible only for installing and uninstalling supporting software, not for
undoing every change made by the example scripts. Each example bootstraps what
it needs and undoes its own artifacts with a cleanup deploy.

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
``auth_socket`` plugin, so the example accounts that authenticate through
``auth_socket`` are only creatable once that plugin is installed;
:func:`ensure_mysql_plugin` loads it as supporting server capability, after
the install barrier.

The Ubuntu half provisions through the distro deb: the demo host's MySQL snap
is gone (no ``mysql``/``mysqldump`` on its PATH, no ``mysql`` entry in
``snap list``, no ``/var/run/mysqld``), so the earlier "the host already runs a
snap server" prerequisite no longer holds and the helper installs what the
examples need. Where a MySQL snap *is* present and running, its socket and
port collide with the deb's daemon, so such a host must remove the snap before
provisioning.

The ``"Alpine"`` family stays absent from :data:`SUPPORTED_FAMILIES`: the
mysql examples guard themselves to Ubuntu and RedHat (``is_mysql_host``), so
an Alpine entry is never asked to run a ``mysql`` command and needs no server
installed; :func:`provision_mysql` filters the inventory by ``family`` and
contacts no host of a family it does not know.

Deprovisioning reverses the install and leaves unrelated host state alone.
While the server still answers root's socket connection -- fronted by a
control-side liveness probe, so a never-provisioned host is skipped instead of
failing the fact gather -- a ``mysql.plugin`` request with ``present=False``
uninstalls ``auth_socket`` on RedHat hosts only (the Ubuntu deb loads it by
default, so uninstalling it there would drop below the pre-provision state).
Then the family's unit is stopped and disabled, ``apt.packages`` purges the
two named debs and a guarded non-interactive ``dpkg -l 'mysql*'`` sweep purges
the versioned packages the metapackage pulled in, and ``dnf.packages`` removes
the union of both major's spellings plus the client RPM before a guarded
elevated action deletes the ``/var/lib/mysql`` data directory the RPM erase
leaves behind.

The module is both importable (``from provision_mysql import provision_mysql``)
and a standalone program::

    uv run python examples/modules/mysql/provision_mysql.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_mysql.py`` rather than ``install.py`` or ``provision.py``: the
flatpak, gem, lxd, go, server and cargo example directories already own those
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
    gather_fact,
    mysql,
    op,
    run,
    server,
    systemd,
    validate_inventory,
)

# Families the mysql examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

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

# The authentication plugin the example accounts ride. Enterprise Linux 10's
# ``mysql8.4-server`` ships ``auth_socket`` as a library under the server's
# plugin directory but neither loads it at start nor lists it in
# ``mysql.plugin``, so ``CREATE USER ... IDENTIFIED WITH auth_socket`` fails
# with ``ERROR 1524: Plugin 'auth_socket' is not loaded`` until it is
# installed. The soname is the basename only -- MySQL resolves it against the
# server's ``plugin_dir``. Module-level constants so the request kwargs stay
# hashable and identical in the prepare and apply phases.
AUTH_SOCKET_PLUGIN = "auth_socket"
AUTH_SOCKET_SONAME = "auth_socket.so"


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
    """Build the parser shared by the mysql examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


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
    the ``mysql`` client. The ``auth_socket`` plugin ships unregistered there,
    so :func:`ensure_mysql_plugin` loads it after the install barrier. Selected
    per distro major in :func:`provision_mysql`.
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
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family."""
    return host.family in SUPPORTED_FAMILIES


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family."""
    return host.family == "RedHat"


def ensure_mysql_plugin(host: Host) -> Generator[OperationRequest]:
    """Load the ``auth_socket`` plugin the example accounts authenticate through.

    Supporting server capability, loaded after the install barrier. The Ubuntu
    deb loads ``auth_socket`` by default, so its request plans no change; the
    Enterprise Linux 10 RPM ships it unregistered, so ``mysql.plugin`` runs
    ``INSTALL PLUGIN auth_socket SONAME 'auth_socket.so'`` (persisted in
    ``mysql.plugin`` across restarts). The request is idempotent on the
    ``MysqlPlugins`` fact, so a host that already lists the plugin sends
    nothing, and it rides ``sudo=True`` under root's socket authentication,
    exactly as the examples do.
    """
    yield op(
        mysql.plugin,
        name="Load the auth_socket plugin",
        plugin=AUTH_SOCKET_PLUGIN,
        soname=AUTH_SOCKET_SONAME,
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

# Control-side liveness probe that fronts the plugin teardown: a bare
# ``mysql`` connection attempt exits 127 with no client and 1 with no server,
# so a host the answer skips is either never-provisioned or already torn down
# -- running the plugin deploy against it would die in fact gather rather
# than report a no-op. The exit status is data, never raised here.
SERVER_PROBE_COMMAND = "mysql -Be 'SELECT 1' >/dev/null 2>&1"


def remove_mysql_plugin(host: Host) -> Generator[OperationRequest]:
    """Uninstall ``auth_socket`` on RedHat hosts only.

    The exact flip of :func:`ensure_mysql_plugin`, restricted to the Enterprise
    Linux family: the Ubuntu deb loads the plugin by default, so the
    provisioner's install request was a no-op there and uninstalling it would
    drop below the pre-provision state. Fact-gated on ``MysqlPlugins``, so a
    host without the plugin plans no statement.
    """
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
    """Install, start and load the plugin on every Ubuntu and RedHat host.

    The inventory is grouped by ``family`` first, so no host is contacted by a
    provisioning step it does not need -- Alpine entries are left alone
    entirely. Ubuntu runs its one ``run`` from :data:`PROVISIONERS`; RedHat is
    split by distro major through :func:`_split_redhat_by_major` and gets one
    ``run`` per group, so EL9 hosts install ``mysql-server`` and EL10 hosts the
    renamed ``mysql8.4-server``. One further ``run`` over the hosts that were
    just provisioned applies :func:`ensure_mysql_plugin`, which loads the
    ``auth_socket`` plugin after the server is accepting socket connections.
    Returns nothing and prints nothing -- it is a pure helper; the caller (this
    module's ``main``) owns the output.

    Each ``run`` drives its deploy to completion over the real SSH transport
    and closes the hosts it opened. An unreachable host or a rejected
    escalation raises ``HostConnectionError`` / ``PrivilegeError``; a failed
    install, service start or plugin statement raises ``CommandError`` naming
    the host and the package, systemctl or mysql command. With no host of a
    family in the inventory that family's step is skipped, and with nothing
    installed the plugin step is skipped too.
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

    # The server has to be accepting socket connections before the plugin can
    # be installed, so this runs after every family's install+service pass.
    if provisioned:
        await run(provisioned, ensure_mysql_plugin)


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check its exit."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"sudo {command}",
                result["exit_status"],
                result["stderr"],
            )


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
    """Tear the MySQL server back down on both families.

    The mirror of :func:`provision_mysql` in reverse: the ``auth_socket``
    plugin while the server still answers -- fronted by the liveness probe, so
    a host without an answering server is skipped instead of failing the fact
    gather -- then the unit down, then the packages, then the leftover data
    directory. Same error contract as the provisioner; families absent from
    the inventory are skipped without being contacted.
    """
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    supported = ubuntu + redhat
    if not supported:
        return

    live = await _live_hosts(supported)
    if live:
        await run(live, remove_mysql_plugin)
    await run(supported, stop_mysql_unit)

    if ubuntu:
        await run(ubuntu, remove_mysql_apt)
        await _run_shell(ubuntu, UBUNTU_MYSQL_SWEEP_COMMAND)
    if redhat:
        await run(redhat, remove_mysql_dnf)
        await _run_shell(redhat, MYSQLDATA_CLEANUP_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether mysql should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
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
        print(f"\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to {action} ==")
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} mysql on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_mysql(inventory)
        else:
            await deprovision_mysql(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== mysql ready (sudo mysql -Be 'SELECT 1' runs on the host) ==")
    else:
        print("== mysql removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
