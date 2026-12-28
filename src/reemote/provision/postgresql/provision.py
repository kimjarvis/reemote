# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the PostgreSQL server on supported Linux families.

This is the wave form of ``examples/modules/postgresql/provision_postgresql.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`PostgresqlProvisionVars` role variables and yields the family's
package, module, service and cleanup requests. Ubuntu installs the
``postgresql`` and ``postgresql-contrib`` debs and brings the ``postgresql``
unit up; RedHat first probes ``dnf module list postgresql`` so Enterprise Linux
9 can enable the ``postgresql:16`` stream while Enterprise Linux 10 (which has
retired modularity) installs the flat AppStream build, then initializes the
cluster with ``postgresql-setup --initdb`` before starting the unit; Alpine
installs ``postgresql17`` and ``postgresql17-contrib`` and starts the OpenRC
init script.

Teardown reverses the install: the service is stopped and disabled while its
unit still exists, the cluster storage is removed where the package erase does
not take it back, the packages are removed (Ubuntu purges both named debs and
sweeps the versioned debs the metapackage pulled in; RedHat removes the
client, server and contrib RPMs and resets the module stream only where
modularity exists), and any leftover data, configuration or account is
cleaned up with guarded elevated shell actions.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``; a host outside
those families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, dnf, openrc, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The Ubuntu metapackage and its contrib extension modules.
UBUNTU_PG_PACKAGES = ("postgresql", "postgresql-contrib")

#: The Enterprise Linux server RPM (``postgresql`` alone is only the client)
#: and its contrib extension modules.
REDHAT_PG_PACKAGES = ("postgresql-server", "postgresql-contrib")

#: The Alpine versioned server package (PostgreSQL 17 on the demo
#: repositories) and its contrib extension modules.
ALPINE_PG_PACKAGES = ("postgresql17", "postgresql17-contrib")

#: The full Enterprise Linux removal set: the client RPM the server pulled in
#: plus the server and contrib pair.
REDHAT_REMOVED_PACKAGES = ("postgresql", *REDHAT_PG_PACKAGES)

#: The ``postgresql`` module stream to enable on Enterprise Linux 9. EL9's flat
#: AppStream build is PostgreSQL 13, too old for the subscription example;
#: Enterprise Linux 10 has no modules at all, so the probe decides.
REDHAT_PG_MODULE = "postgresql"
REDHAT_PG_STREAM = "16"

#: Control-side listing probed ahead of the install, non-interactively (``-y``,
#: elevated -- an unprivileged listing can stall on a repo's vendor GPG-import
#: prompt). An EL10 host without modular metadata exits non-zero and prints
#: ``Error: No matching Modules to list`` on stderr; the ``sh -c`` wrapper
#: discards stderr and absorbs the non-zero exit so the expected probe never
#: traces as a failed command, leaving an empty stdout that parses as no streams.
MODULE_LIST_COMMAND = (
    f"sh -c 'dnf -y module list {REDHAT_PG_MODULE} 2>/dev/null || true'"
)

#: The unit / init-script name shared by Debian's wrapper unit, Enterprise
#: Linux's own server unit and Alpine's init script.
PG_SERVICE = "postgresql"

#: Initialize the Enterprise Linux cluster if it has never been initialized.
#: ``PG_VERSION`` is the first file ``initdb`` writes, so its presence answers
#: "already done"; the distro's own ``postgresql-setup --initdb`` applies the
#: RPM's configured data directory and SELinux file contexts.
INITDB_COMMAND = (
    "sh -c 'set -e; [ -s /var/lib/pgsql/data/PG_VERSION ] || postgresql-setup --initdb'"
)

#: RedHat leftovers ``dnf remove`` does not take back: the initialized data
#: directory (guarded on the same PG_VERSION marker) and the RPM-created
#: account (guarded on existing). A never-provisioned host exits 0 unchanged.
PGDATA_CLEANUP_COMMAND = (
    "sh -c 'if [ -s /var/lib/pgsql/data/PG_VERSION ]; then "
    "rm -rf /var/lib/pgsql/data; fi; "
    "if id postgres >/dev/null 2>&1; then userdel postgres; fi'"
)

#: Ubuntu: purge the versioned debs the metapackage brought in. ``dpkg -l``
#: with the glob lists them (and the meta names again, harmlessly); the ``ii``
#: filter keeps installed rows only, and an empty list skips the purge. The
#: purge carries the library's own non-interactive apt preamble.
UBUNTU_PG_SWEEP_COMMAND = (
    "sh -c 'pkgs=$(dpkg -l \"postgresql*\" 2>/dev/null | awk \"/^ii/ {print \\$2}\"); "
    "if [ -n \"$pkgs\" ]; then DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" '
    '-o Dpkg::Options::="--force-confold" '
    "purge $pkgs; fi'"
)

#: RedHat: undo the EL9 ``dnf.module`` enable the provisioner may have run.
#: ``reset`` (not ``disable``) is the true inverse, and the ``module list``
#: guard skips EL10 hosts, whose DNF5 has no modularity.
MODULE_RESET_COMMAND = (
    f"sh -c 'if dnf -q module list {REDHAT_PG_MODULE} >/dev/null 2>&1; "
    f"then dnf -y module reset {REDHAT_PG_MODULE}; fi'"
)

#: Alpine leftovers ``apk del`` does not take back: the initialized data
#: directory (``/var/lib/postgresql/<major>/data``), the config directory or
#: symlink, and the account the package created. Every branch is guarded so a
#: host that never had PostgreSQL is a clean no-op.
ALPINE_PG_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/postgresql ]; then rm -rf /var/lib/postgresql; fi; "
    "if [ -L /etc/postgresql ] || [ -d /etc/postgresql17 ]; then "
    "rm -rf /etc/postgresql17; rm -f /etc/postgresql; fi; "
    "if id postgres >/dev/null 2>&1; then userdel postgres 2>/dev/null || true; fi'"
)


class PostgresqlProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["postgresql.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the PostgreSQL server should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def available_streams(stdout: str) -> tuple[str, ...]:
    """The unique stream names in a ``dnf module list postgresql`` table."""
    found: set[str] = set()
    for line in stdout.splitlines():
        tokens = line.split()
        if (
            len(tokens) >= 2
            and tokens[0] == REDHAT_PG_MODULE
            and tokens[1] != REDHAT_PG_MODULE
        ):
            found.add(tokens[1])
    return tuple(sorted(found))


def _stream_version(stream: str) -> tuple[int, str]:
    """Sort key placing numeric streams in version order, the rest below."""
    return (int(stream), "") if stream.isdigit() else (-1, stream)


def pick_stream(streams: tuple[str, ...]) -> str | None:
    """The stream to enable: the documented ``16`` if offered, else the newest."""
    if not streams:
        return None
    if REDHAT_PG_STREAM in streams:
        return REDHAT_PG_STREAM
    return max(streams, key=_stream_version)


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[PostgresqlProvisionVars]) -> Deploy:
    """Install or remove PostgreSQL on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`PostgresqlProvisionVars`
            per host (``resolve_vars(PostgresqlProvisionVars,
            "postgresql.provision", inventory)``).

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
                    name="Install postgresql and postgresql-contrib",
                    packages=UBUNTU_PG_PACKAGES,
                    sudo=True,
                )
                yield op(
                    systemd.service,
                    name="Start and enable postgresql",
                    service=PG_SERVICE,
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            elif family == "RedHat":
                result = yield act(
                    Shell,
                    command=MODULE_LIST_COMMAND,
                    name="List postgresql module streams",
                    sudo=True,
                )
                stream = pick_stream(available_streams(result["stdout"]))
                if stream is not None:
                    yield op(
                        dnf.module,
                        name=f"Enable the {REDHAT_PG_MODULE}:{stream} module",
                        module=REDHAT_PG_MODULE,
                        stream=stream,
                        sudo=True,
                    )
                yield op(
                    dnf.packages,
                    name="Install postgresql-server and postgresql-contrib",
                    packages=REDHAT_PG_PACKAGES,
                    sudo=True,
                )
                result = yield act(
                    Shell,
                    command=INITDB_COMMAND,
                    name="Initialize the PostgreSQL cluster",
                    sudo=True,
                )
                _check(host, INITDB_COMMAND, result)
                yield op(
                    systemd.service,
                    name="Start and enable postgresql",
                    service=PG_SERVICE,
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install postgresql17 and postgresql17-contrib",
                    packages=ALPINE_PG_PACKAGES,
                    doas=True,
                )
                yield op(
                    openrc.service,
                    name="Start and enable postgresql",
                    service=PG_SERVICE,
                    running=True,
                    enabled=True,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                systemd.service,
                name="Stop and disable postgresql",
                service=PG_SERVICE,
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                apt.packages,
                name="Remove postgresql and postgresql-contrib",
                packages=UBUNTU_PG_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=UBUNTU_PG_SWEEP_COMMAND,
                name="Purge versioned PostgreSQL packages",
                sudo=True,
            )
            _check(host, UBUNTU_PG_SWEEP_COMMAND, result)
        elif family == "RedHat":
            yield op(
                systemd.service,
                name="Stop and disable postgresql",
                service=PG_SERVICE,
                running=False,
                enabled=False,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=PGDATA_CLEANUP_COMMAND,
                name="Remove the PostgreSQL data directory and account",
                sudo=True,
            )
            _check(host, PGDATA_CLEANUP_COMMAND, result)
            yield op(
                dnf.packages,
                name="Remove postgresql, postgresql-server and postgresql-contrib",
                packages=REDHAT_REMOVED_PACKAGES,
                present=False,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=MODULE_RESET_COMMAND,
                name="Reset the postgresql module stream",
                sudo=True,
            )
            _check(host, MODULE_RESET_COMMAND, result)
        else:
            yield op(
                openrc.service,
                name="Stop and disable postgresql",
                service=PG_SERVICE,
                running=False,
                enabled=False,
                doas=True,
            )
            yield op(
                apk.packages,
                name="Remove postgresql17 and postgresql17-contrib",
                packages=ALPINE_PG_PACKAGES,
                present=False,
                doas=True,
            )
            result = yield act(
                Shell,
                command=ALPINE_PG_CLEANUP_COMMAND,
                name="Remove PostgreSQL data, config and account",
                doas=True,
            )
            _check(host, ALPINE_PG_CLEANUP_COMMAND, result)

    return deploy


__all__ = ["PostgresqlProvisionVars", "provision"]
