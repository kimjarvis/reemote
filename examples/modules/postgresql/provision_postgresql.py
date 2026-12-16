# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision PostgreSQL on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``postgresql`` namespace drives the ``psql`` client against a
cluster that is already up and deliberately neither installs nor initializes a
server. Every fact gather and every command the examples send would fail on a
host without a server, so this script installs, initializes and starts the
server on Ubuntu, RedHat and Alpine hosts -- and removes it again on request.

The other example scripts in this directory assume PostgreSQL is already
present on their hosts and do not call this script to install it; they only
import utility functions such as :func:`inventory_parser`,
:func:`escalation` and :func:`attach_postgresql_privilege` from here. Run this
script separately to provision the hosts before the examples, or deprovision
them afterwards.

``--inventory`` (``-i``) is required and must name an existing inventory file.
``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
PostgreSQL; ``--present False`` (``-p False``, also accepted as ``-p=False``)
uninstalls it and returns the hosts to their previous state. This script is
responsible only for installing and uninstalling supporting software, not for
undoing every change made by the example scripts. Each example undoes its own
artifacts with a cleanup deploy.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y postgresql postgresql-contrib    # Ubuntu
    sudo dnf module enable -y postgresql:16                  # RedHat, EL9 only
    sudo dnf -y install postgresql-server postgresql-contrib # RedHat
    sudo postgresql-setup --initdb                           # RedHat, without a cluster
    apk add postgresql17 postgresql17-contrib                # Alpine
    sudo systemctl enable --now postgresql                   # Ubuntu and RedHat
    rc-update add postgresql && rc-service postgresql start  # Alpine

The installs are real operations: each family's deploy yields its package
manager's requests (``apt.packages`` / ``dnf.packages`` / ``apk.packages``,
``packages`` set to the names above, with ``sudo=True`` on Ubuntu/RedHat and
``doas=True`` on Alpine, where stock images ship no ``sudo``), driven by
``run`` over the default ``Host.from_inventory`` factory. They install over
the real SSH transport and are idempotent on that manager's installed-packages
fact -- a host that already has them plans no change and sends nothing. The
families split the server differently, which is why the tuples differ:
Debian/Ubuntu names the server package ``postgresql``, Enterprise Linux calls
it ``postgresql-server``, and Alpine packages it as ``postgresql17`` plus the
contrib modules. ``postgresql-contrib``/``postgresql17-contrib`` is asked for
on all three, because the extension example installs a module out of it.

On Enterprise Linux the server version is chosen, not taken -- but only where
the host still lets it be. The Enterprise Linux 9 flat AppStream build is
PostgreSQL 13, which predates the ``WITH (connect = false)`` sub-option of
``CREATE SUBSCRIPTION`` that ``postgresql_subscription.py`` pre-provisions with
-- the subscription example would fail server-side there. The ``postgresql``
*module* carries newer streams, so on EL9 ``install_postgresql_dnf`` first
yields a ``dnf.module`` request for ``postgresql:16`` (idempotent on the
enabled-modules fact: a host with the stream already on plans no change), then
installs from it; sixteen is the stream the EL9 demo hosts resolve and it is
new enough for every statement the namespace renders. Enterprise Linux 10 has
retired modularity -- DNF5 lists no modules at all, so that same
``dnf module enable postgresql:16`` fails with ``missing groups or modules``
and its flat AppStream build (16 there, not 13) is already new enough. The
helper therefore does not assume the module exists: ``provision_postgresql``
probes each RedHat host control-side (``dnf -y module list postgresql``,
elevated and read-only, exactly as the standalone ``dnf_module`` example does)
before the install and records the stream each really offers in
:data:`PG_STREAMS`. ``install_postgresql_dnf`` gates the ``dnf.module`` request
on that table (``when=has_postgresql_module``), so an EL9 host enables its
stream first while an EL10 host skips the module and ``dnf.packages`` installs
the plain ``postgresql-server`` from the base repository -- the service step
below brings it up either way. Ubuntu needs no such choice: its ``postgresql``
default dependency already points at a version (16 on the demo host) that
supports the whole namespace. Alpine's ``postgresql17`` package likewise ships
PostgreSQL 17, new enough for every statement.

Cluster initialization has no operation counterpart -- reemote's ``postgresql``
namespace manages catalog objects, not the storage cluster -- so it rides a
``Shell`` *action* through ``gather_action``, as :data:`INITDB_COMMAND`. The
command is self-guarding: ``[ -s /var/lib/pgsql/data/PG_VERSION ] ||
postgresql-setup --initdb``. ``PG_VERSION`` is the first file ``initdb`` writes,
so an initialized cluster makes the whole step a no-op and nothing is sent that
would refuse to overwrite a live data directory (``postgresql-setup --initdb``
itself errors out on a non-empty one). Only RedHat runs it: Ubuntu's
``postgresql-common`` postinst creates, registers and starts its default
cluster as part of the apt install, and Alpine's ``/etc/init.d/postgresql``
script runs its own ``setup``/``initdb`` automatically when ``rc-service
postgresql start`` finds the data directory uninitialized.

The service is the last barrier for all three families. Ubuntu and RedHat share
the unit name ``postgresql.service`` (Debian's wrapper unit that starts every
registered cluster, Enterprise Linux's own), so ``start_postgresql`` yields
``systemd.service(service="postgresql", running=True, enabled=True, sudo=True)``
for them. Alpine uses OpenRC, so the same deploy yields
``openrc.service(service="postgresql", running=True, enabled=True, doas=True)``
for Alpine hosts. Both are idempotent on their unit-state facts, and both are
what the examples' ``psql`` socket connections depend on: without a running
server the first fact read fails rather than reporting an empty cluster.

Actions act immediately and cannot run inside a deploy (prepare must never
send, and the generator is re-invoked per phase), so :func:`provision_postgresql`
awaits each deploy barrier to completion first and only then fans the shell step
out, and re-opens the hosts the finished ``run`` closed.

Provisioning is a *root* job throughout: package managers write a root-owned
database, ``postgresql-setup`` needs root to drop to ``postgres``, and the
service managers need root to talk to them. The examples themselves need the
opposite identity -- the ``postgres`` OS user, which is what a stock
peer-authentication ``pg_hba.conf`` admits for the superuser role -- so they
attach ``privilege = {"sudo_user": "postgres"}`` on Ubuntu/RedHat and
``privilege = {"doas_user": "postgres"}`` on Alpine entries (via
:func:`attach_postgresql_privilege`) only *after* provisioning. The examples'
requests are elevated with ``sudo=True`` on Ubuntu/RedHat and ``doas=True`` on
Alpine (via :func:`escalation`).

Deprovisioning reverses the install and leaves unrelated host state alone. The
service goes down first -- while the server package is still installed, so the
family's service operation can talk to a unit file that still exists. On
Enterprise Linux a guarded elevated action removes the initialized data
directory (only when its ``PG_VERSION`` marker is there) and drops the
``postgres`` account (only while it exists), then ``dnf.packages`` removes the
client, server and contrib RPMs and a guarded ``dnf module reset`` undoes the
EL9 module stream only where modularity exists. On Ubuntu ``apt.packages``
purges the two named debs and a guarded non-interactive ``dpkg -l 'postgresql*'``
sweep purges the versioned server and client debs the metapackage pulled in.
On Alpine ``apk.packages`` removes the two named packages and a guarded action
cleans any data/config directory and account the cluster left behind. The
module is both importable (``from provision_postgresql import provision_postgresql``)
and a standalone program::

    uv run python examples/modules/postgresql/provision_postgresql.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_postgresql.py`` rather than ``install.py`` or ``provision.py``: the
flatpak and server example directories already own those module names, and the
offline example harness imports every example in one process, where a reused
basename would resolve ``from ... import`` against the wrong directory's cached
helper.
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
    apk,
    apt,
    dnf,
    gather_action,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)

# Families the postgresql examples cover; an inventory entry of any other
# family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The OS account the server packages create and a stock pg_hba.conf admits over
# the local socket by peer authentication.
POSTGRES_OS_USER = "postgres"

# The Ubuntu packages that give the examples a server, a ``psql`` client and the
# ``postgres`` OS user: ``postgresql`` is the metapackage that pulls the default
# version's server, and ``postgresql-contrib`` the extension modules one example
# installs. Module-level tuples, so the request kwargs stay hashable and
# identical in the prepare and apply phases.
UBUNTU_PG_PACKAGES = ("postgresql", "postgresql-contrib")

# The Enterprise Linux pair for the same step. The server RPM is named
# ``postgresql-server`` there (``postgresql`` is only the client), and contrib is
# its own package on both families. The same pair is installed on EL10, where it
# resolves from the flat AppStream build rather than a module stream.
REDHAT_PG_PACKAGES = ("postgresql-server", "postgresql-contrib")

# The Alpine pair: the versioned server package (PostgreSQL 17 on the demo
# repositories) plus its contrib extension modules.
ALPINE_PG_PACKAGES = ("postgresql17", "postgresql17-contrib")

# The ``postgresql`` module stream to install from on Enterprise Linux 9. The
# EL9 flat AppStream build is PostgreSQL 13, which has neither the ``connect``
# nor the ``enabled`` sub-option of ``CREATE SUBSCRIPTION`` that the
# subscription example uses; the module carries 16, and ``dnf.module`` is
# idempotent on the enabled-modules fact. Enterprise Linux 10 has no modules at
# all, so this stream is only offered to hosts the probe below finds it on.
REDHAT_PG_MODULE = "postgresql"
REDHAT_PG_STREAM = "16"

#: Control-side listing probed once per RedHat host ahead of the install, and
#: non-interactively (``-y``, elevated -- an unprivileged listing can stall on a
#: repo's vendor GPG-import prompt). An EL10 host without modular metadata exits
#: non-zero with an empty table, which parses as no streams. The same probe the
#: standalone ``dnf_module`` example uses.
MODULE_LIST_COMMAND = f"dnf -y module list {REDHAT_PG_MODULE}"

#: The probe's outcome, frozen by :func:`provision_postgresql` before either
#: deploy phase: RedHat host name -> the ``(module, stream)`` pair the host
#: really offers. Empty at import (the offline harness builds the documented
#: default request), and stable across prepare and apply, so the determinism
#: guard never sees a mutating argument. A host absent here has no module
#: (EL10), so its ``dnf.module`` request is skipped and the base package is
#: installed instead.
PG_STREAMS: dict[str, tuple[str, str]] = {}

# The unit / init-script name on all three families: Debian's
# ``postgresql.service`` wrapper, Enterprise Linux's own server unit, and
# Alpine's ``/etc/init.d/postgresql`` script share the name.
PG_SERVICE = "postgresql"

# Initialize the Enterprise Linux cluster if it has never been initialized.
# ``PG_VERSION`` is the first file ``initdb`` writes, so its presence answers
# "already done" without consulting a fact namespace that does not exist; the
# distro's own ``postgresql-setup --initdb`` is used rather than a raw
# ``initdb`` because it reads the RPM's configured data directory and applies
# the SELinux file contexts the server needs. Carried by an elevated ``sh -c``
# so the test and the initialization happen in one round-trip on the host.
INITDB_COMMAND = (
    "sh -c 'set -e; [ -s /var/lib/pgsql/data/PG_VERSION ] || postgresql-setup --initdb'"
)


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
    """Build the parser shared by the postgresql examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def escalation(host: Host) -> dict[str, bool]:
    """The per-family escalation flags for a request acting as ``postgres``.

    Ubuntu and RedHat images ship ``sudo``, while the Alpine demo image has no
    ``sudo`` at all -- only passwordless ``doas -n``. Reads static
    ``host.family`` so both deploy phases produce the same request kwargs.
    """
    if host.family == "Alpine":
        return {"doas": True}
    return {"sudo": True}


def attach_postgresql_privilege(inventory: list[dict[str, Any]]) -> None:
    """Attach the run-as ``postgres`` privilege section to supported entries.

    The shared inventory carries no privilege section. Ubuntu and RedHat
    entries get ``sudo_user`` so ``sudo=True`` requests become ``sudo -u
    postgres``; Alpine entries get ``doas_user`` so ``doas=True`` requests
    become ``doas -n -u postgres``. A stock peer-authenticated ``pg_hba.conf``
    admits the ``postgres`` role over the local socket for that OS user only,
    and the facts' elevated fallback reads the same run-as user. Called after
    provisioning, because package and service requests run as root.
    """
    for entry in inventory:
        if entry.get("family") == "Alpine":
            entry["privilege"] = {"doas_user": POSTGRES_OS_USER}
        elif entry.get("family") in SUPPORTED_FAMILIES:
            entry["privilege"] = {"sudo_user": POSTGRES_OS_USER}


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family."""
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family."""
    return host.family == "RedHat"


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family."""
    return host.family == "Alpine"


def is_systemd_host(host: Host) -> bool:
    """``when`` guard: Ubuntu or RedHat, the families whose services use systemd."""
    return host.family in ("Ubuntu", "RedHat")


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a PostgreSQL server, i.e. a supported family."""
    return host.family in SUPPORTED_FAMILIES


def has_postgresql_module(host: Host) -> bool:
    """``when`` guard: a RedHat host the probe found a ``postgresql`` module on.

    Reads only stable data -- ``host.family`` from the static inventory entry
    and the pre-deployment :data:`PG_STREAMS` table -- never a mutable fact, so
    the prepare and apply phases reach the same skip decision.
    """
    return host.family == "RedHat" and host.name in PG_STREAMS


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


def install_postgresql_apt(host: Host) -> Generator[OperationRequest]:
    """Install the PostgreSQL server and contrib modules with ``apt.packages``."""
    yield op(
        apt.packages,
        name="Install postgresql and postgresql-contrib",
        packages=UBUNTU_PG_PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )


def install_postgresql_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable the host's ``postgresql`` module stream (EL9), then install the server."""
    module, stream = PG_STREAMS.get(host.name, (REDHAT_PG_MODULE, REDHAT_PG_STREAM))
    yield op(
        dnf.module,
        name=f"Enable the {module}:{stream} module",
        module=module,
        stream=stream,
        sudo=True,
        when=has_postgresql_module,
    )
    yield op(
        dnf.packages,
        name="Install postgresql-server and postgresql-contrib",
        packages=REDHAT_PG_PACKAGES,
        sudo=True,
        when=is_redhat,
    )


def install_postgresql_apk(host: Host) -> Generator[OperationRequest]:
    """Install PostgreSQL and its contrib modules with ``apk.packages``."""
    yield op(
        apk.packages,
        name="Install postgresql17 and postgresql17-contrib",
        packages=ALPINE_PG_PACKAGES,
        doas=True,
        when=is_alpine,
    )


def start_postgresql(host: Host) -> Generator[OperationRequest]:
    """Start and enable ``postgresql`` on both the systemd and OpenRC families.

    Two requests with static family guards: the systemd request serves Ubuntu
    and RedHat, the OpenRC request serves Alpine. The driver skips the
    non-matching request on each host without materializing it.
    """
    yield op(
        systemd.service,
        name="Start and enable postgresql",
        service=PG_SERVICE,
        running=True,
        enabled=True,
        sudo=True,
        when=is_systemd_host,
    )
    yield op(
        openrc.service,
        name="Start and enable postgresql",
        service=PG_SERVICE,
        running=True,
        enabled=True,
        doas=True,
        when=is_alpine,
    )


def stop_postgresql(host: Host) -> Generator[OperationRequest]:
    """Stop and disable ``postgresql`` on both the systemd and OpenRC families."""
    yield op(
        systemd.service,
        name="Stop and disable postgresql",
        service=PG_SERVICE,
        running=False,
        enabled=False,
        sudo=True,
        when=is_systemd_host,
    )
    yield op(
        openrc.service,
        name="Stop and disable postgresql",
        service=PG_SERVICE,
        running=False,
        enabled=False,
        doas=True,
        when=is_alpine,
    )


def remove_postgresql_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the two debs the provisioner named."""
    yield op(
        apt.packages,
        name="Remove postgresql and postgresql-contrib",
        packages=UBUNTU_PG_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
        when=is_ubuntu,
    )


def remove_postgresql_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove client, server and contrib in one transaction."""
    yield op(
        dnf.packages,
        name="Remove postgresql, postgresql-server and postgresql-contrib",
        packages=("postgresql", *REDHAT_PG_PACKAGES),
        present=False,
        sudo=True,
        when=is_redhat,
    )


def remove_postgresql_apk(host: Host) -> Generator[OperationRequest]:
    """Alpine: remove the server and contrib packages."""
    yield op(
        apk.packages,
        name="Remove postgresql17 and postgresql17-contrib",
        packages=ALPINE_PG_PACKAGES,
        present=False,
        doas=True,
        when=is_alpine,
    )


# Each inventory family's install deploy -- its package manager, its module
# stream (if any) and its server packages, frozen into one or two requests.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_postgresql_apt,
    "RedHat": install_postgresql_dnf,
    "Alpine": install_postgresql_apk,
}

# The families whose package install leaves the cluster uninitialized, mapped to
# the elevated shell step that finishes the job. Ubuntu is absent (its postinst
# initializes the default cluster) and so is Alpine (its OpenRC init script
# initializes the data directory on first start).
INITDB_COMMANDS: dict[str, str] = {"RedHat": INITDB_COMMAND}

# RedHat leftovers ``dnf remove`` does not take back: the initialized data
# directory (guarded on the same PG_VERSION marker initdb's guard tested) and
# the RPM-created account (guarded on existing). A never-provisioned host
# matches neither test and exits 0 unchanged.
PGDATA_CLEANUP_COMMAND = (
    "sh -c 'if [ -s /var/lib/pgsql/data/PG_VERSION ]; then "
    "rm -rf /var/lib/pgsql/data; fi; "
    "if id postgres >/dev/null 2>&1; then userdel postgres; fi'"
)

# Ubuntu: purge the versioned debs the metapackage brought in. ``dpkg -l`` with
# the glob lists them (and the meta names again, harmlessly); the ``ii`` filter
# keeps installed rows only, and an empty list skips the purge entirely. The
# purge carries the library's own non-interactive apt preamble (issue #123).
UBUNTU_PG_SWEEP_COMMAND = (
    "sh -c 'pkgs=$(dpkg -l \"postgresql*\" 2>/dev/null | awk \"/^ii/ {print \\$2}\"); "
    "if [ -n \"$pkgs\" ]; then DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" '
    '-o Dpkg::Options::="--force-confold" '
    "purge $pkgs; fi'"
)

# RedHat: undo the EL9 ``dnf.module`` enable the provisioner may have run.
# ``reset`` (not ``disable``) is the true inverse -- it clears the stream mark
# instead of replacing it -- and the ``module list`` guard skips EL10 hosts,
# whose DNF5 has no modularity and rejects the verb outright.
MODULE_RESET_COMMAND = (
    f"sh -c 'if dnf -q module list {REDHAT_PG_MODULE} >/dev/null 2>&1; "
    f"then dnf -y module reset {REDHAT_PG_MODULE}; fi'"
)

# Alpine leftovers ``apk del`` does not take back: the initialized data
# directory (the init script writes ``/var/lib/postgresql/<major>/data``) and
# the config directory/symlink plus the account the package created. Every
# branch is guarded so a host that never had PostgreSQL is a clean no-op.
ALPINE_PG_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/postgresql ]; then rm -rf /var/lib/postgresql; fi; "
    "if [ -L /etc/postgresql ] || [ -d /etc/postgresql17 ]; then "
    "rm -rf /etc/postgresql17; rm -f /etc/postgresql; fi; "
    "if id postgres >/dev/null 2>&1; then userdel postgres 2>/dev/null || true; fi'"
)


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    Runs per family, because the escalator differs: ``sudo=True`` on
    Ubuntu/RedHat, passwordless ``doas=True`` on Alpine. ``gather_action``
    re-connects and closes each host when it finishes. An action's exit status
    is data, so a non-zero result is raised as a ``CommandError`` naming the
    host and the escalated command.
    """
    by_family: dict[str, list[dict[str, Any]]] = {}
    for family in SUPPORTED_FAMILIES:
        group = [entry for entry in entries if entry.get("family") == family]
        if group:
            by_family[family] = group
    for family, group in by_family.items():
        hosts = [Host.from_inventory(entry) for entry in group]
        elevated = {"doas": True} if family == "Alpine" else {"sudo": True}
        prefix = "doas -n" if family == "Alpine" else "sudo"
        try:
            results = await gather_action(hosts, Shell, command=command, **elevated)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    f"{prefix} {command}",
                    result["exit_status"],
                    result["stderr"],
                )


async def _probe_postgresql_modules(entries: list[dict[str, Any]]) -> None:
    """Freeze :data:`PG_STREAMS` for these RedHat hosts ahead of the install."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=MODULE_LIST_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for entry in entries:
        result = results.get(entry["host"])
        stream = pick_stream(available_streams(result["stdout"] if result else ""))
        if stream is not None:
            PG_STREAMS[entry["host"]] = (REDHAT_PG_MODULE, stream)


async def provision_postgresql(inventory: list[dict[str, Any]]) -> None:
    """Install, initialize and start PostgreSQL on the supported hosts.

    Returns nothing and prints nothing -- it is a pure helper; the caller owns
    the output. Unsupported families are left alone entirely.
    """
    installed: list[dict[str, Any]] = []
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        if family == "RedHat":
            await _probe_postgresql_modules(entries)
        await run(entries, deploy)
        command = INITDB_COMMANDS.get(family)
        if command:
            await _run_shell(entries, command)
        installed.extend(entries)
    if installed:
        await run(installed, start_postgresql)


async def deprovision_postgresql(inventory: list[dict[str, Any]]) -> None:
    """Tear the PostgreSQL server back down on the supported hosts.

    The mirror of :func:`provision_postgresql` in reverse: service down,
    cluster storage gone, packages out, module stream reset -- with the same
    barrier rhythm and family-specific escalations. Other families are never
    contacted.
    """
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    alpine = [entry for entry in inventory if entry.get("family") == "Alpine"]
    supported = ubuntu + redhat + alpine
    if not supported:
        return

    await run(supported, stop_postgresql)

    if redhat:
        await _run_shell(redhat, PGDATA_CLEANUP_COMMAND)
    if ubuntu:
        await run(ubuntu, remove_postgresql_apt)
        await _run_shell(ubuntu, UBUNTU_PG_SWEEP_COMMAND)
    if redhat:
        await run(redhat, remove_postgresql_dnf)
        await _run_shell(redhat, MODULE_RESET_COMMAND)
    if alpine:
        await run(alpine, remove_postgresql_apk)
        await _run_shell(alpine, ALPINE_PG_CLEANUP_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether postgresql should be present (True) or absent (False)",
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
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} postgresql on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_postgresql(inventory)
        else:
            await deprovision_postgresql(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== postgresql ready "
            "(sudo -u postgres psql or doas -n -u postgres psql runs against a live cluster) =="
        )
    else:
        print("== postgresql removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
