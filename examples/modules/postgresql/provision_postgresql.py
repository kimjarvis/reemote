# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision a PostgreSQL cluster on the Ubuntu and RedHat demo hosts before the postgresql examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/postgresql/``: the
reemote ``postgresql`` namespace drives the ``psql`` client against a cluster
that is already up and deliberately neither installs nor initializes a server,
and no demo host of either family is handed over with one the examples can
reach. The Enterprise Linux hosts carry no ``postgresql-server`` RPM at all --
no ``psql``, no data directory, no socket -- and the Ubuntu host's apt cluster
admits only the ``postgres`` OS user, so a fact read or statement sent as
anyone else is refused. Every fact gather and every command the examples send
would therefore fail before doing anything, so this module installs,
initializes and starts the server first -- on both families the sibling
examples run on, because a host with no server cannot answer either.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y postgresql postgresql-contrib    # Ubuntu
    sudo dnf module enable -y postgresql:16                  # RedHat, EL9 only
    sudo dnf -y install postgresql-server postgresql-contrib # RedHat
    sudo postgresql-setup --initdb                           # RedHat
    sudo systemctl enable --now postgresql                   # Ubuntu and RedHat

The installs are real operations: each family's deploy yields its package
manager's requests (``apt.packages`` / ``dnf.packages``, ``packages`` set to the
names above, ``sudo=True``), driven by ``run`` over the default
``Host.from_inventory`` factory, so they install over the real SSH transport and
are idempotent on that manager's installed-packages fact -- a host that already
has them plans no change and sends nothing. The two families split the server
differently, which is why the tuples differ: Debian/Ubuntu names the server
package ``postgresql`` and ships ``postgres`` as an ordinary OS user, while
Enterprise Linux calls it ``postgresql-server`` and the RPM creates the
``postgres`` account. ``postgresql-contrib`` is asked for on both, because the
extension example installs a module out of that package.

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
elevated and read-only, exactly as the standalone ``dnf_module`` example now
does) before the install and records the stream each really offers in
:data:`PG_STREAMS`. ``install_postgresql_dnf`` gates the ``dnf.module`` request
on that table (``when=has_postgresql_module``), so an EL9 host enables its
stream first while an EL10 host skips the module and ``dnf.packages`` installs
the plain ``postgresql-server`` from the base repository -- the service step
below brings it up either way. Ubuntu needs no such choice: its ``postgresql``
default dependency already points at a version (16 on the demo host) that
supports the whole namespace.

Cluster initialization has no operation counterpart -- reemote's ``postgresql``
namespace manages catalog objects, not the storage cluster -- so it rides a
``Shell`` *action* through ``gather_action``, as :data:`INITDB_COMMAND`. The
command is self-guarding: ``[ -s /var/lib/pgsql/data/PG_VERSION ] ||
postgresql-setup --initdb``. ``PG_VERSION`` is the first file ``initdb`` writes,
so an initialized cluster makes the whole step a no-op and nothing is sent that
would refuse to overwrite a live data directory (``postgresql-setup --initdb``
itself errors out on a non-empty one). Only RedHat runs it: Ubuntu's
``postgresql-common`` postinst creates, registers and starts its default
cluster as part of the apt install, which is why the apt half needs only the
packages and the service.

The service is the last barrier for both families, and the same request serves
them -- the unit is ``postgresql.service`` on each (Debian's wrapper unit that
starts every registered cluster, Enterprise Linux's own) -- so
``start_postgresql`` yields ``systemd.service(service="postgresql",
running=True, enabled=True, sudo=True)``. It is idempotent on the
unit-active/unit-enabled facts, and it is what the examples' ``psql`` socket
connections depend on: without a running server the first fact read fails
rather than reporting an empty cluster.

Actions act immediately and cannot run inside a deploy (prepare must never
send, and the generator is re-invoked per phase), so :func:`provision_postgresql`
awaits each deploy barrier to completion first and only then fans the shell step
out, and re-opens the hosts the finished ``run`` closed.

Provisioning is a *root* job throughout: package managers write a root-owned
database, ``postgresql-setup`` needs root to drop to ``postgres``, and
``systemctl`` needs root to talk to the manager. The examples themselves need
the opposite identity -- the ``postgres`` OS user, which is what a stock
peer-authentication ``pg_hba.conf`` admits for the superuser role -- so they
attach ``privilege = {"sudo_user": "postgres"}`` to their entries only *after*
this helper returns. Call :func:`provision_postgresql` before that attach (see
any sibling example's ``main``), never after: a privileged ``apt``/``dnf``
request would be run as ``postgres`` and fail.

The ``"Alpine"`` family is deliberately absent from :data:`PROVISIONERS`. The
postgresql examples guard themselves to Ubuntu and RedHat, so an Alpine entry is
never asked to run a ``psql`` command and needs no server installed; the helper
contacts no host of a family it does not know.

The module is importable (``from provision_postgresql import
provision_postgresql``) and also runnable on its own to provision the hosts
without running an example::

    uv run python examples/modules/postgresql/provision_postgresql.py

The basename is deliberately not ``install.py`` or ``provision.py``: the
flatpak and server example directories already own those module names, and the
offline example harness imports every example in one process, where a reused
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
    Shell,
    apt,
    dnf,
    gather_action,
    op,
    run,
    systemd,
    validate_inventory,
)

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

# The unit the examples' ``psql`` connections need running: Debian's
# ``postgresql.service`` wrapper (it starts every registered cluster) and
# Enterprise Linux's own server unit share the name.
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


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same eligibility
    decision and the determinism guard holds.
    """
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    The same static read of ``host.family``. Enterprise Linux is the family that
    needs the module stream and the initialization step, so this is the guard
    those halves of the provisioning hang off.
    """
    return host.family == "RedHat"


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a PostgreSQL server, i.e. is Ubuntu or RedHat.

    Composes the two single-family guards, so it still reads only static
    inventory data inside a stable module-level function. The Alpine demo host
    fails it, which is what keeps a server out of the host the examples skip.
    """
    return is_ubuntu(host) or is_redhat(host)


def has_postgresql_module(host: Host) -> bool:
    """``when`` guard: a RedHat host the probe found a ``postgresql`` module on.

    Reads only stable data -- ``host.family`` from the static inventory entry
    (dnf, and the enabled-modules fact behind the request, only exist in the
    ``"RedHat"`` family) and the pre-deployment :data:`PG_STREAMS` table -- never
    a mutable fact, and stays a module-level function, so the prepare and apply
    phases reach the same skip decision. A non-RedHat host fails the family half;
    an EL10 host, whose module listing came back empty, fails the table half and
    has its ``dnf.module`` request skipped before it is materialized, so only the
    plain ``dnf.packages`` install runs for it.
    """
    return host.family == "RedHat" and host.name in PG_STREAMS


def available_streams(stdout: str) -> tuple[str, ...]:
    """The unique stream names in a ``dnf module list postgresql`` table.

    A data row starts with the module name in its first column and the stream in
    its second; the table header, the metadata-expiration line, the trailing hint
    and an EL10 ``No matching Modules to list`` notice all fail the first-token
    test, and a host with no module metadata yields no rows.
    """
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
    """The stream to enable: the documented ``16`` if offered, else the newest.

    ``None`` when the host offers no stream at all -- the caller's signal to leave
    the host out of :data:`PG_STREAMS`, and so out of the ``dnf.module`` request.
    """
    if not streams:
        return None
    if REDHAT_PG_STREAM in streams:
        return REDHAT_PG_STREAM
    return max(streams, key=_stream_version)


def install_postgresql_apt(host: Host) -> Generator[OperationRequest]:
    """Install the PostgreSQL server and contrib modules with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has both debs plans no change and
    sends nothing. Installing writes the root-owned dpkg database, so the
    request is flagged ``sudo=True`` and the driver elevates the rendered
    ``apt-get -y ... install postgresql postgresql-contrib``. PostgreSQL
    Common's postinst initializes and registers the default cluster during this
    transaction, which is why the Ubuntu half carries no initialization step.
    """
    yield op(
        apt.packages,
        name="Install postgresql and postgresql-contrib",
        packages=UBUNTU_PG_PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )


def install_postgresql_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable the host's ``postgresql`` module stream (EL9), then install the server.

    The RedHat half of the same step. The ``dnf.module`` request turns the probed
    stream on -- idempotent on the enabled-modules fact, so a host already on it
    plans no change -- because the EL9 AppStream build is too old for the
    subscription example's ``CREATE SUBSCRIPTION ... WITH (connect = false)``. It
    is gated on ``when=has_postgresql_module``: a host the probe found no stream
    on (Enterprise Linux 10, whose DNF5 has retired modularity) skips this request
    entirely and takes the base package instead. ``dnf.packages`` is idempotent on
    the installed-packages fact for the ``postgresql-server``/``postgresql-contrib``
    pair -- from the enabled stream on EL9, from the flat AppStream build on EL10.
    Both transactions write the root-owned rpm database, hence ``sudo=True`` on
    each request.

    The RPM ships an empty ``/var/lib/pgsql`` and creates no cluster: the
    initialization the Ubuntu postinst did is the ``Shell`` step
    :func:`provision_postgresql` runs between this deploy and the service.
    """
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


def start_postgresql(host: Host) -> Generator[OperationRequest]:
    """Start and enable ``postgresql.service`` with ``systemd.service``.

    One deploy serves both families -- the unit name is ``postgresql`` on each.
    ``systemd.service`` is idempotent on the unit's active and enabled facts, so
    a host already serving connections sends nothing, and the request is
    flagged ``sudo=True`` because talking to the service manager is root's job.
    The examples' ``psql`` connections need this: with the server down, the
    first fact read fails instead of reporting an empty cluster.
    """
    yield op(
        systemd.service,
        name="Start and enable postgresql",
        service=PG_SERVICE,
        running=True,
        enabled=True,
        sudo=True,
        when=is_supported,
    )


# Each inventory family's install deploy -- its package manager, its module
# stream (if any) and its server packages, frozen into one or two requests.
# ``"Alpine"`` has no entry: the postgresql examples skip that family, so no
# server is installed on it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_postgresql_apt,
    "RedHat": install_postgresql_dnf,
}

# The families whose package install leaves the cluster uninitialized, mapped to
# the elevated shell step that finishes the job. Ubuntu is absent: its postinst
# initializes and registers the default cluster inside the apt transaction.
INITDB_COMMANDS: dict[str, str] = {"RedHat": INITDB_COMMAND}


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here. An
    action's exit status is data, so a non-zero result is raised as a
    ``CommandError`` naming the host and the elevated command; an unreachable
    host or a rejected sudo credential still raises ``HostConnectionError`` /
    ``PrivilegeError`` from the fan-out itself.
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


async def _probe_postgresql_modules(entries: list[dict[str, Any]]) -> None:
    """Freeze :data:`PG_STREAMS` for these RedHat hosts ahead of the install.

    One read-only, elevated ``dnf -y module list postgresql`` per host through
    ``gather_action``, awaited before either deploy phase so the table the
    ``when=has_postgresql_module`` guard reads stays stable across prepare and
    apply. A host that offers a ``postgresql`` stream (EL9) is recorded with the
    stream to enable -- the documented ``16`` if it carries it, else the newest it
    does; a host that offers none (EL10, modularity retired) is left out, so its
    module request is skipped and the plain base package is installed. The
    listing's exit status is deliberately not checked: an EL10 host exits
    non-zero with an empty table, which simply parses as no streams. As in
    :func:`_run_shell`, fresh ``Host`` objects are built here and
    ``gather_action`` closes the connections it opened.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(
        hosts, Shell, command=MODULE_LIST_COMMAND, sudo=True
    )
    for entry in entries:
        result = results.get(entry["host"])
        stream = pick_stream(available_streams(result["stdout"] if result else ""))
        if stream is not None:
            PG_STREAMS[entry["host"]] = (REDHAT_PG_MODULE, stream)


async def provision_postgresql(inventory: list[dict[str, Any]]) -> None:
    """Install, initialize and start PostgreSQL on the Ubuntu and RedHat hosts.

    The shared prerequisite every postgresql example awaits before its own
    logic. On Enterprise Linux it first probes each RedHat host's module streams
    (control-side, read-only) and freezes them into :data:`PG_STREAMS`, so the
    install enables the ``postgresql`` module only on a host that offers one
    (EL9) and installs the plain base package where modularity is gone (EL10).
    Then one ``run`` per family for the install, driven by that family's deploy
    from :data:`PROVISIONERS`; the family's initialization step from
    :data:`INITDB_COMMANDS`, if it has one, after that barrier; and the shared
    service deploy across the same hosts. The inventory is grouped by
    ``family`` first, so no host is contacted by a package manager it does not
    have, and an entry of an unknown family -- the Alpine host -- is left alone
    entirely. Returns nothing and prints nothing -- it is a pure helper; the
    caller (an example's ``main`` or this module's) owns the output.

    Await this *before* attaching a ``privilege`` section to the entries: every
    request and the shell step run as root, while the examples' ``psql``
    requests run as the ``postgres`` OS user (see the module docstring).

    Each ``run`` drives its deploy to completion over the real SSH transport and
    closes the hosts it opened. An unreachable host or a rejected sudo
    credential raises ``HostConnectionError`` / ``PrivilegeError``; a failed
    install or a non-zero initialization raises ``CommandError`` naming the host
    and the command. With no host of a family in the inventory that family's
    steps are skipped.
    """
    installed: list[dict[str, Any]] = []
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        # 0. On Enterprise Linux, find out which hosts really carry a
        #    ``postgresql`` module before deciding to enable one: EL9 does,
        #    EL10's DNF5 has retired modularity. The table the guard reads is
        #    frozen here, before either deploy phase, so both agree on it.
        if family == "RedHat":
            await _probe_postgresql_modules(entries)
        # 1. The family's packages (and, on EL9, the module stream they resolve
        #    from).
        await run(entries, deploy)
        # 2. The cluster initialization no operation covers, once the RPM that
        #    owns postgresql-setup is on the host. Ubuntu skips this -- its
        #    postinst already did it.
        command = INITDB_COMMANDS.get(family)
        if command:
            await _run_shell(entries, command)
        installed.extend(entries)

    # 3. One barrier for both families: the server has to be up and enabled
    #    before a psql connection -- fact read or operation -- can succeed.
    if installed:
        await run(installed, start_postgresql)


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
        hosts = [entry["host"] for entry in inventory if entry.get("family") == family]
        if not hosts:
            continue
        provisioned = True
        print(
            f"== Provisioning PostgreSQL on the {family} hosts: {', '.join(hosts)} =="
        )
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        await provision_postgresql(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== postgresql ready (sudo -u postgres psql runs against a live cluster) ==")


if __name__ == "__main__":
    asyncio.run(main())
