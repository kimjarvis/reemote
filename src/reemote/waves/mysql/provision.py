# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the MySQL server on supported Linux families.

This is the wave form of ``examples/modules/mysql/provision_mysql.py``. The
wave reads its per-host ``present`` flag from the resolved
:class:`MysqlProvisionVars` role variables and yields the family's package,
service, plugin and cleanup requests. Ubuntu installs the split
``mysql-server`` and ``mysql-client`` debs and brings the ``mysql`` unit up;
RedHat gathers ``server.LinuxDistribution`` first because Enterprise Linux 10
renamed the server RPM from ``mysql-server`` to ``mysql8.4-server`` while both
establish the ``mysqld`` unit. After the server is up, the ``auth_socket``
plugin is loaded because Enterprise Linux 10 ships it unregistered and the
examples' accounts authenticate through it. That plugin request reads the
server through the freshly installed ``mysql`` client, so a ``FileExists``
barrier on the client path splits it into the wave after the package and
service requests: the plugin is planned only once the binary exists, and a
dry preview stops at the barrier instead of materializing the plugin's fact
against a host that has no client yet.

Teardown reverses the install: while the server still answers a root socket
ping, fronted by an elevated shell probe whose exit status is data, RedHat
unloads ``auth_socket`` (the Ubuntu deb loads it by default, so uninstalling
it there would drop below the pre-provision state), then the family's unit is
stopped and disabled, the packages are removed -- Ubuntu purges both named
debs and sweeps the versioned debs the metapackage pulled in; RedHat removes
both majors' spellings plus the client RPM and deletes the leftover
``/var/lib/mysql`` data directory.

Target families are ``Ubuntu`` and ``RedHat``. The ``Alpine`` family is
deliberately absent, matching the mysql examples' own guard; a host outside
the supported families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apt, dnf, files, mysql, server, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, fact

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The Ubuntu pair that gives the examples a server and the client their
#: commands run: Debian splits the daemon from the ``mysql`` binary.
UBUNTU_MYSQL_PACKAGES = ("mysql-server", "mysql-client")

#: The unit the mysql-server deb installs on Debian/Ubuntu; Enterprise Linux
#: calls the same daemon ``mysqld``.
UBUNTU_MYSQL_UNIT = "mysql"

#: The Enterprise Linux RPM that owns both the ``mysqld`` server and the
#: ``mysql`` client. This is the EL9-and-earlier name.
REDHAT_MYSQL_PACKAGES = ("mysql-server",)

#: The same server under its Enterprise Linux 10 name: EL10 dropped
#: ``mysql-server`` and ships the versioned ``mysql8.4-server``, which
#: installs the identical ``mysqld`` unit and client.
REDHAT_MYSQL_PACKAGES_EL10 = ("mysql8.4-server",)

#: First Enterprise Linux major whose archive carries ``mysql8.4-server``
#: instead of ``mysql-server``.
REDHAT_MYSQL_EL10_MAJOR = 10

#: The unit name the mysql-server RPM installs on Enterprise Linux.
REDHAT_MYSQL_UNIT = "mysqld"

#: The authentication plugin the example accounts ride. Enterprise Linux 10's
#: ``mysql8.4-server`` ships it as a library under the server's plugin
#: directory but does not register it; ``mysql.plugin`` installs it from the
#: soname, which MySQL resolves against the server's ``plugin_dir``.
AUTH_SOCKET_PLUGIN = "auth_socket"
AUTH_SOCKET_SONAME = "auth_socket.so"

#: The client binary both families' package requests install and the mysql
#: module's facts shell out to. ``mysql.plugin`` reads ``MysqlPlugins`` through
#: it, so the wave gates the plugin request behind a ``FileExists`` barrier on
#: this path -- a dry preview plans the installs without applying them and must
#: not materialize the plugin against a host with no ``mysql`` yet.
MYSQL_CLIENT_PATH = "/usr/bin/mysql"

#: The union of both Enterprise Linux spellings of the server, plus the client
#: RPM each pulls in: the base image has no mysql client, so naming it is part
#: of the exact reversal. Names the host never had are fact-gated no-ops.
REDHAT_REMOVED_PACKAGES = (
    "mysql",
    *REDHAT_MYSQL_PACKAGES,
    *REDHAT_MYSQL_PACKAGES_EL10,
)

#: The data directory the RPM created on first start and its erase leaves
#: behind (the Ubuntu deb's postrm purge does take its half away). Guarded on
#: existing, so a never-provisioned host exits 0 having changed nothing.
MYSQLDATA_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/mysql ]; then rm -rf /var/lib/mysql; fi'"
)

#: Ubuntu: purge the versioned debs the metapackage brought in. ``dpkg -l``
#: with the glob lists them (and the named meta debs again, harmlessly); the
#: ``ii`` filter keeps installed rows only, and an empty list skips the purge.
#: Same non-interactive apt preamble the library's own ``apt.packages`` emits:
#: a hand-written ``apt-get`` that may ask a question hangs the teardown on a
#: ``postrm`` waiting for stdin.
UBUNTU_MYSQL_SWEEP_COMMAND = (
    "sh -c 'pkgs=$(dpkg -l \"mysql*\" 2>/dev/null | awk \"/^ii/ {print \\$2}\"); "
    "if [ -n \"$pkgs\" ]; then DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" '
    '-o Dpkg::Options::="--force-confold" '
    "purge $pkgs; fi'"
)

#: Control-side liveness probe that fronts the plugin teardown: a bare
#: ``mysql`` connection attempt exits 127 with no client and 1 with no server,
#: so a host the answer skips is either never-provisioned or already torn down
#: -- running the plugin deploy against it would die in fact gather rather
#: than report a no-op. The exit status is data, never raised here.
SERVER_PROBE_COMMAND = "mysql -Be 'SELECT 1' >/dev/null 2>&1"


class MysqlProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["mysql.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the MySQL server should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def _redhat_major(info: dict[str, Any]) -> int:
    """The Enterprise Linux release major from a ``LinuxDistribution`` read.

    ``major`` arrives as an integer (or ``None`` when unreadable); an
    unparseable value returns ``0`` so the host takes the historical
    ``mysql-server`` route, which EL9 and earlier carry.
    """
    major = info.get("major")
    try:
        return int(major) if major is not None else 0
    except (TypeError, ValueError):
        return 0


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[MysqlProvisionVars]) -> Deploy:
    """Install or remove MySQL on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`MysqlProvisionVars` per
            host (``resolve_vars(MysqlProvisionVars, "mysql.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        if hv.present:
            if family == "Ubuntu":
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
            else:
                info = yield fact(
                    server.LinuxDistribution,
                    name="Read Linux distribution",
                )
                if _redhat_major(info) >= REDHAT_MYSQL_EL10_MAJOR:
                    packages = REDHAT_MYSQL_PACKAGES_EL10
                    name = "Install mysql8.4-server"
                else:
                    packages = REDHAT_MYSQL_PACKAGES
                    name = "Install mysql-server"
                yield op(
                    dnf.packages,
                    name=name,
                    packages=packages,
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
            found = yield fact(
                files.FileExists,
                MYSQL_CLIENT_PATH,
                name="Check whether the mysql client is installed",
            )
            if not found:
                return
            yield op(
                mysql.plugin,
                name="Load the auth_socket plugin",
                plugin=AUTH_SOCKET_PLUGIN,
                soname=AUTH_SOCKET_SONAME,
                sudo=True,
            )
            return

        # The plugin can only be uninstalled while the server still answers
        # root's socket connection; the probe's exit status is data.
        result = yield act(
            Shell,
            command=SERVER_PROBE_COMMAND,
            name="Probe the MySQL server",
            sudo=True,
        )
        if family == "RedHat" and result["exit_status"] == 0:
            yield op(
                mysql.plugin,
                name="Unload the auth_socket plugin",
                plugin=AUTH_SOCKET_PLUGIN,
                present=False,
                sudo=True,
            )
        unit = UBUNTU_MYSQL_UNIT if family == "Ubuntu" else REDHAT_MYSQL_UNIT
        yield op(
            systemd.service,
            name=f"Stop and disable {unit}",
            service=unit,
            running=False,
            enabled=False,
            sudo=True,
        )
        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove mysql-server and mysql-client",
                packages=UBUNTU_MYSQL_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=UBUNTU_MYSQL_SWEEP_COMMAND,
                name="Purge versioned MySQL packages",
                sudo=True,
            )
            _check(host, UBUNTU_MYSQL_SWEEP_COMMAND, result)
        else:
            yield op(
                dnf.packages,
                name="Remove mysql, mysql-server and mysql8.4-server",
                packages=REDHAT_REMOVED_PACKAGES,
                present=False,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=MYSQLDATA_CLEANUP_COMMAND,
                name="Remove the MySQL data directory",
                sudo=True,
            )
            _check(host, MYSQLDATA_CLEANUP_COMMAND, result)

    return deploy


__all__ = ["MysqlProvisionVars", "provision"]
