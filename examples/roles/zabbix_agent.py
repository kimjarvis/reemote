# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``zabbix_agent`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.zabbix_agent`; this script is the runnable artifact -- a
plain ``main()`` that does what every reemote program does, with no shared
runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``zabbix_agent`` role mapping (``server``, ``serveractive``, ``version``
   and the rest of the :class:`~reemote.roles.zabbix_agent.ZabbixAgentVars`
   fields) is bound under the bare field names -- ``zabbix_agent_server`` in
   the inventory sets ``server``.
3. **Await** the factory -- ``zabbix_agent(vars_set)`` is ``async def``
   because it downloads the vendor signing key control-side before returning
   the deploy. That IO runs even under ``dry`` (§6.3). Here the overrides
   move the repository into this script (§"Prerequisite" below), so the
   factory has no IO of its own left to do and ``main`` fetches the key.
4. Drive the deploy with ``run_waves``: a ``dry=True`` preview first, then
   the real apply.

Installing and running
----------------------

The role renders ``zabbix_agentd.conf.j2`` with Jinja2, so the ``templates``
extra is required::

    uv run python examples/roles/zabbix_agent.py

Or with the extra named explicitly::

    uv run --extra templates python examples/roles/zabbix_agent.py

The control machine needs outbound HTTP to ``repo.zabbix.com`` (the signing key,
which this script fetches once before the first wave) and each target needs egress
to the same host for its own manager: the apt archive on Ubuntu, the
``rhel/<major>`` one on RedHat. Hosts outside the ``"Ubuntu"`` and ``"RedHat"``
families never reach the deploy at all -- the release gate drops them, exactly as the
role's own family guard would -- and so does a target-family host whose release the
vendor has no 7.0 archive for (§"The lane table" below).

Prerequisite -- the vendor repository
-------------------------------------

No stock archive carries the three packages the role installs
(``zabbix-agent``, ``zabbix-sender``, ``zabbix-get``): they live on
``repo.zabbix.com`` only. So the example writes that repository itself, through the
package-manager modules, and hands the packages over the wave the role's own
install will read:

* ``apt.key`` places the armored vendor key in ``/etc/apt/trusted.gpg.d/``, gated on
  its key id so a converged host reports no change;
* ``apt.repo`` writes the ``deb`` line for the suite the host's lane names and
  refreshes the index (``update_cache``);
* ``dnf.packages`` installs the SELinux policy tooling the role's exemption read
  needs, unscoped, from the release's own archives;
* ``dnf.repo`` writes the ``[zabbix]`` file, whose ``$releasever`` dnf expands;
* ``dnf.packages`` installs the trio on the RedHat side, scoped to that one
  repository with ``repos=("zabbix",)``.

Each carries a ``when`` guard, so a host is offered the other family's lines as
skips, and an Ubuntu host is offered every suite's ``deb`` line and runs only the
one its lane chose. Every one of them lands in the wave ahead of the role's package
requests -- the driver applies each request before pulling the next out of a wave.

The scoped install is needed because EPEL carries Zabbix packages of its own on
both supported majors, and none of them is spelled the way the role asks. On EPEL 9
``zabbix-agent`` is a Zabbix 6.0 (``1:6.0.48-1.el9``): the epoch outranks the
vendor's un-epochled ``7.0.32``, so an unscoped request resolves ``zabbix-agent`` to
EPEL, which requires EPEL's ``zabbix`` package -- the archive that still owns
``/usr/bin/zabbix_get`` and ``/usr/bin/zabbix_sender`` -- and the transaction dies
at its test with ``file /usr/bin/zabbix_sender conflicts between attempted
installs``. On EPEL 10 there is no ``zabbix-agent`` package at all: the archive
publishes the dotted ``zabbix7.0-agent``, which *provides* the plain name, so an
unscoped request takes EPEL's stream wherever the vendor has no candidate -- and
there the vendor wins only on a release comparison (``7.0.32-release2`` over
``7.0.32-1``), never on the name. Scoping the transaction to the vendor repository
settles both without consulting either -- ``repos`` renders dnf's
``--disablerepo='*' --enablerepo=zabbix`` -- so the prerequisite installs three
``7.0.32`` packages, the role's own (unscoped) package request then reads the trio
as installed and reports no change, and no EPEL ``zabbix`` is ever pulled in. The apt
side needs no such scope, since there the vendor version really is the newer one.
Nothing on this path is the role's own EPEL lane: ``repo`` is overridden to
``"other"``, so the ``epel_packages`` rename never runs -- the role's D17 note
carries the names EPEL really publishes.

The tooling request answers for the role's own SELinux stage. That stage
exempts ``zabbix_agent_t`` from enforcement, and to decide whether it must it reads
``semanage permissive -l``, unprivileged -- a binary from
``policycoreutils-python-utils``, which the role never installs past EL8 (D20) and
which the two images ship differently: CentOS Stream 9 carries it, AlmaLinux 10.3
does not, and there the read did not even reach a refusal -- it exited 127 and took
the whole deploy down with a ``CommandError``. Guarding the family away would have
kept the example honest only by leaving that lane untested, so the prerequisite
installs the package instead. The
vendor archive carries no such name, and the request is deliberately unscoped for the
same reason -- the tool belongs to the release. It stays on the host afterwards, see
§"The undo pass".

The repository cannot come from the role's own stage on these hosts.
:attr:`~reemote.roles.zabbix_agent.ZabbixAgentVars.repo` ``= "zabbix"`` looks the
(``version``, codename) pair up in the role's ``sign_keys`` table, which is upstream's
4.4-era one and lists no ``noble`` row, so a 24.04 host raises the D4
:class:`ValueError` at its release read. The example therefore overrides ``repo`` to
``"other"`` -- the role's own spelling for "managed outside me" -- and ``version`` to
``"7.0"``, the release whose vendor archive serves both supported families here (4.4 has
no ``rhel/9`` directory either). ``server`` and ``serveractive`` are overridden to a
placeholder Zabbix server, so the rendered configuration names a source instead of
reproducing upstream's empty ``Server=`` line.

The lane table
--------------

Which suite the ``deb`` line names is decided control-side, from
:data:`ZABBIX_LANES`: five ``(family, release)`` pairs measured against the vendor
index in December 2026, not a probe of what some host's package cache happens to
offer. ``repo.zabbix.com`` keys its Ubuntu archive by suite, and all three suites the
demo fleet runs -- ``jammy``, ``noble``, ``resolute`` -- publish the trio the role
installs, each as ``1:7.0.32-2+ubuntu<release>``; ``rhel/9`` and ``rhel/10`` publish
the same trio as ``0:7.0.32-release2``, and their ``baseurl`` needs no literal at all
because dnf expands ``$releasever`` to the major the host reports.

:func:`select_zabbix_lanes` reads each target-family host's
``server.LinuxDistribution`` once, keys the table with that host's codename or major,
and keeps only the rows. The kept Ubuntu hosts are grouped by suite and the deploy
yields one ``apt.repo`` request per group, ``when``-guarded on the group's host names,
so every Ubuntu host is offered the line its own release was built against and the
plan tree prints the suite it chose. A pair the table has no row for is dropped with a
printed skip line: an EL major the vendor has no tree for would otherwise aim dnf at a
missing directory, and an Ubuntu host would otherwise be handed another release's
suite, where the trio resolves and then dies on "E: Unable to correct problems, you
have held broken packages".

That refusal used to be the whole gate. A single ``ZABBIX_CODENAME = "noble"``
constant wrote 24.04's suite for every Ubuntu host, so the guard that kept the
example honest contacted each host, read its codename and dropped the two that
disagreed: jammy and resolute were never installed, which is why this row of the
matrix carried one Ubuntu cell. The table is what lets those hosts run instead of
being refused -- the vendor serves them, the example simply had no line for them.

``main`` drives the deploy twice: a ``dry=True`` preview first, then the real
apply. The signing key is fetched in ``main``, before either pass, and the dry pass
parks at each host's release read -- ``fact(LsbRelease)`` on Ubuntu,
``fact(LinuxDistribution)`` on RedHat -- so it plans one wave deep: every
prerequisite request, then that barrier on every supported host. A
converged rerun is the honest preview: run the whole program a second time and
every package, repository and configuration line reports no change, and the
restart-handler wave disappears -- the checkpoint's notification set holds none
of the notifying request names. The one exception is the role's own RedHat
SELinux exemption: ``Allow zabbix_agent to start (SELinux)`` re-plans
``semanage permissive -a`` on every pass, because its ``PermissiveDomains`` read
is the unprivileged ``semanage permissive -l``, which an enforcing host refuses
(``ValueError: SELinux policy is not managed or store cannot be accessed``), so
the request never sees the exemption it made. The tooling above is the difference
between that re-planned line and a hard stop: where the image ships no ``semanage``
the read is a ``CommandError`` (exit 127) and the deploy never reaches the exemption.
The re-plan is upstream's own behaviour, not this example's -- the request is a no-op
command and its name sits outside the role's notifying set, so nothing downstream
changes. On RedHat one stage disappears outright: with ``repo: "other"`` the role
never reaches its own ``.repo`` writes, so
``Do a yum clean`` is not issued at all (D15) and the example's ``dnf.repo`` request
stands in for that whole wave.

The undo pass
-------------

Like the apache example's restore finally, ``main`` ends by handing the host
back -- a plain ``run`` of the removal directions for everything this script
and the role together placed: ``systemd.service`` down-and-disables
``zabbix-agent``; a guarded elevated ``semanage permissive -d`` drops the SELinux
exemption the role re-applies every pass; the three packages come out
(``purge=True`` on apt); the artifacts go (Ubuntu one ``apt.repo`` removal per
suite the lane table can name -- the line this host's lane wrote is the one that
matches, the others plan as no-ops -- plus the global-trust keyring, RedHat the
``[zabbix]`` repo file -- issue #107's ``zabbix`` residue); and ``files.directory``
clears ``/etc/zabbix`` of the rendered ``zabbix_agentd.conf`` an RPM would otherwise
leave as a ``.rpmsave``. Fact-gated throughout, so an untouched host plans nothing.
The one thing the example installs and does not hand back is ``SELINUX_TOOLING``: it
belongs to the release rather than to Zabbix, and removing it would only re-break the
next run.
"""

import asyncio
import io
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
    gather_action,
    gather_fact,
    op,
    resolve_vars,
    run,
    run_waves,
    scoped,
    server,
    systemd,
    validate_inventory,
)
from reemote.modules import apt, dnf, files
from reemote.roles import ZabbixAgentVars, zabbix_agent

#: The Zabbix release the example installs. 4.4 -- the role's default -- has no
#: ``rhel/9`` directory and no suite for any current Ubuntu release on
#: ``repo.zabbix.com``; this one serves both supported families on the demo hosts.
ZABBIX_VERSION = "7.0"

#: The ``(family, release)`` pairs the Zabbix 7.0 archive really serves, measured
#: against ``repo.zabbix.com`` in December 2026: ``zabbix/7.0/ubuntu/dists`` has a
#: ``main`` index for ``jammy``, ``noble`` and ``resolute``, and each of the three
#: publishes ``zabbix-agent``, ``zabbix-sender`` and ``zabbix-get`` as
#: ``1:7.0.32-2+ubuntu<release>``; ``zabbix/7.0/rhel/9`` and ``zabbix/7.0/rhel/10``
#: each publish the same trio as ``0:7.0.32-release2``. A release outside those five
#: pairs is absent from the table -- ``bookworm`` 404s, and no older Ubuntu suite
#: carries a 7.0 build -- so the table is the claim and its provenance is its date.
#:
#: The value is the Ubuntu suite the ``deb`` line names, or ``None`` for RedHat, whose
#: baseurl leaves ``$releasever`` for dnf to expand and so needs no literal. Presence
#: of the key is therefore what gates a host: :func:`select_zabbix_lanes` keeps the
#: rows and drops everything else, rather than installing an Ubuntu host against
#: another release's suite or pointing dnf at a directory the vendor never made.
ZABBIX_LANES: dict[tuple[str, str], str | None] = {
    ("Ubuntu", "jammy"): "jammy",
    ("Ubuntu", "noble"): "noble",
    ("Ubuntu", "resolute"): "resolute",
    ("RedHat", "9"): None,
    ("RedHat", "10"): None,
}

#: The Zabbix server the rendered configuration allows for passive checks and reports
#: active checks to. Upstream leaves both variables empty; the example names a
#: placeholder so the converged agent has a server line worth reading.
ZABBIX_SERVER = "192.168.1.10"

#: The vendor signing key, the short id ``apt.key`` gates on, and the keyring path --
#: the same trio the role's Debian stage uses, in D3's global-trust location so the
#: ``deb`` line needs no ``signed-by`` option.
ZABBIX_KEY_URL = "http://repo.zabbix.com/zabbix-official-repo.key"
ZABBIX_KEY_ID = "A14FE591"
ZABBIX_KEYRING = "/etc/apt/trusted.gpg.d/zabbix-official-repo.gpg"

#: The two repositories, both served from :data:`ZABBIX_REPO_BASE`. The apt file
#: keeps the name the role gives its own (``repo_zabbix_com_zabbix_<version>_ubuntu``)
#: and the dnf file the vendor's ``[zabbix]`` id, with ``$releasever`` left for dnf to
#: expand. Neither copies the role's second, non-supported repository: one archive is
#: enough for the three packages.
ZABBIX_REPO_BASE = f"http://repo.zabbix.com/zabbix/{ZABBIX_VERSION}"
ZABBIX_VERSION_FILED = ZABBIX_VERSION.replace(".", "_")
ZABBIX_APT_FILENAME = f"repo_zabbix_com_zabbix_{ZABBIX_VERSION_FILED}_ubuntu"
ZABBIX_DNF_BASEURL = f"{ZABBIX_REPO_BASE}/rhel/$releasever/$basearch/"


def zabbix_apt_line(suite: str) -> str:
    """The ``deb`` line naming one proven Ubuntu lane's suite.

    ``apt.repo`` writes a literal line and matches it on its parsed identity, so the
    suite is the only thing the Ubuntu lanes differ in -- and the one thing that
    cannot be guessed: a host handed another release's suite resolves the trio against
    builds compiled against that release's libraries and dies on "E: Unable to correct
    problems, you have held broken packages".
    """
    return f"deb {ZABBIX_REPO_BASE}/ubuntu {suite} main"


#: The Ubuntu suites :data:`ZABBIX_LANES` proves, oldest first, derived from the table
#: so the two cannot drift: the deploy writes one ``apt.repo`` request per suite some
#: armed host actually runs, and the undo names every one of them.
ZABBIX_UBUNTU_SUITES: tuple[str, ...] = tuple(
    suite
    for (family, _release), suite in ZABBIX_LANES.items()
    if family == "Ubuntu" and suite is not None
)

#: The trio the role installs, restated here for the repository-scoped RedHat
#: prerequisite. Same names as the role's default
#: :attr:`~reemote.roles.zabbix_agent.ZabbixAgentVars.packages`.
ZABBIX_PACKAGES = ("zabbix-agent", "zabbix-sender", "zabbix-get")

#: The package owning ``/usr/sbin/semanage``, which the role's SELinux stage reads
#: (``semanage permissive -l``) before it exempts ``zabbix_agent_t``. The role stops
#: installing it at EL8 (D20) and the demo images differ: CentOS Stream 9 already
#: carries ``3.6-9.el9``, while the read on AlmaLinux 10.3 answered exit 127 -- its
#: appstream publishes ``3.11-1.el10`` -- so the example installs the package itself
#: rather than gating the lane away. Unscoped and written ahead of the ``dnf.repo``
#: request, so the name resolves from the release and never from the vendor archive;
#: presence is fact-based, so the host that already carries it plans no change.
SELINUX_TOOLING: tuple[str, ...] = ("policycoreutils-python-utils",)

#: The id of the repository file ``dnf.repo`` writes below, and the scope of the
#: scoped install -- the id dnf's ``--enablerepo`` takes.
ZABBIX_REPO_ID = "zabbix"

#: Bound above the inventory's ``zabbix_agent`` mapping: the pinned release, the
#: repository this script manages (the default cannot survive D4's table), and the two
#: server addresses. A mapping in ``inventory.json`` still supplies anything else.
ZABBIX_OVERRIDES: dict[str, object] = {
    "version": ZABBIX_VERSION,
    "repo": "other",
    "server": ZABBIX_SERVER,
    "serveractive": ZABBIX_SERVER,
}


def is_ubuntu(host: Host) -> bool:
    """The apt family: ``host.family == "Ubuntu"``."""
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """The dnf family: ``host.family == "RedHat"``."""
    return host.family == "RedHat"


#: The unit the role starts and enables, the config tree it renders into, and
#: the permissive domain the SELinux stage re-adds every pass.
ZABBIX_SERVICE = "zabbix-agent"
ZABBIX_CONF_DIR = "/etc/zabbix"
ZABBIX_PERMISSIVE_DOMAIN = "zabbix_agent_t"

#: The SELinux exemption lives outside every operation's reach -- the role
#: runs ``semanage permissive -a`` as its own act -- so the undo rides one
#: guarded elevated action: remove the domain only where it is actually
#: listed, exit 0 on a host the example never served.
ZABBIX_PERMISSIVE_UNDO_COMMAND = (
    "sh -c 'if semanage permissive -l 2>/dev/null | grep -qx "
    f"{ZABBIX_PERMISSIVE_DOMAIN}; "
    f"then semanage permissive -d {ZABBIX_PERMISSIVE_DOMAIN}; fi'"
)


def undo_zabbix_agent(host: Host) -> Generator[OperationRequest]:
    """Stop the agent, drop the vendor artifacts, remove packages and config.

    Service first while the unit file exists, then the family's repository
    and key artifacts, then the package trio, then the rendered config tree.
    Branches read only ``host.family`` -- static inventory data -- and every
    request is fact-gated: a host the demo never touched sends nothing.
    """
    if host.family not in ("Ubuntu", "RedHat"):
        return
    yield op(
        systemd.service,
        name="Stop and disable zabbix-agent",
        service=ZABBIX_SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    if host.family == "Ubuntu":
        # One removal per suite the lane table can name: this pass reads only
        # ``host.family``, while the managed file holds whichever line the host's own
        # lane wrote, and a filename-scoped ``apt.repo`` removal matches a *line*. The
        # suites this host did not get therefore plan as no-ops, and the one it did get
        # is the one that empties the file, which apt then unlinks.
        for suite in ZABBIX_UBUNTU_SUITES:
            yield op(
                apt.repo,
                name=f"Remove the Zabbix Ubuntu repository ({suite})",
                src=zabbix_apt_line(suite),
                filename=ZABBIX_APT_FILENAME,
                present=False,
                sudo=True,
            )
        yield op(
            files.file,
            name=f"Remove {ZABBIX_KEYRING}",
            path=ZABBIX_KEYRING,
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove the Zabbix packages",
            packages=ZABBIX_PACKAGES,
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.repo,
            name="Remove the Zabbix RHEL repository",
            src=ZABBIX_REPO_ID,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Remove the Zabbix packages",
            packages=ZABBIX_PACKAGES,
            present=False,
            sudo=True,
        )
    yield op(
        files.directory,
        name=f"Remove {ZABBIX_CONF_DIR}",
        path=ZABBIX_CONF_DIR,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy (plus the RedHat semanage action) over both families."""
    entries = [entry for entry in inventory if entry.get("family") in ("Ubuntu", "RedHat")]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_zabbix_agent)
    redhat = [Host.from_inventory(entry) for entry in inventory if entry.get("family") == "RedHat"]
    if redhat:
        try:
            results = await gather_action(
                redhat, Shell, command=ZABBIX_PERMISSIVE_UNDO_COMMAND, sudo=True
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in redhat))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, ZABBIX_PERMISSIVE_UNDO_COMMAND, result["exit_status"], result["stderr"]
                )
    print("\n== Undo pass: zabbix-agent removed, repo/key/config handed back ==")


def release_key(family: str, info: dict[str, Any]) -> str | None:
    """The :data:`ZABBIX_LANES` key for one host's distribution read.

    Ubuntu keys on its codename, since that is what the vendor's ``dists`` directory
    is named; Enterprise Linux on the numeric major, since that is what dnf expands
    ``$releasever`` to. ``None`` -- a release file with no codename, a major that is
    missing or unparseable -- means the table cannot be consulted, so the host is
    skipped rather than installed against a guess.
    """
    if family == "Ubuntu":
        release_meta = info.get("release_meta") or {}
        return (release_meta.get("VERSION_CODENAME") or "").strip() or None
    try:
        return str(int(info.get("major")))
    except (TypeError, ValueError):
        return None


async def select_zabbix_lanes(
    entries: list[dict[str, Any]],
) -> tuple[
    list[dict[str, Any]],
    list[tuple[str, str, str | None]],
    list[tuple[str, str]],
]:
    """Inventory entries with a proven repository, plus what runs and what does not.

    Returns ``(armed, lanes, skipped)``. ``armed`` holds the target-family entries whose
    ``(family, release)`` pair :data:`ZABBIX_LANES` carries -- the only entries the
    deploy and the undo pass may contact. Nothing is written into them: the lane moves
    the ``deb`` line this script writes, not a role variable, so ``version`` and
    ``repo`` stay at the uniform call-site ``overrides``. ``lanes`` triples each armed
    host's name with the release label ``main`` prints and the suite the table
    chose, ``None`` on RedHat, where ``$releasever`` names the directory itself. A
    target-family host with no row (an Ubuntu the vendor has no 7.0 suite for, an EL
    major with no ``rhel/<major>`` tree, a release the read could not name) is dropped
    and named in ``skipped``, so it is never handed another release's line and never
    armed for a teardown either. Entries of another family are dropped in silence, as
    before: the role's own family guard ignores them. The hosts this read builds are
    closed here -- the deploy runs its own passes afterwards, and a pre-run fact read
    must not leave an idle SSH session behind.
    """
    target = [entry for entry in entries if entry.get("family") in ("Ubuntu", "RedHat")]
    hosts = [Host.from_inventory(entry) for entry in target]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    armed: list[dict[str, Any]] = []
    lanes: list[tuple[str, str, str | None]] = []
    skipped: list[tuple[str, str]] = []
    for entry in target:
        family = entry["family"]
        info = distros.get(entry["host"]) or {}
        key = release_key(family, info)
        name = info.get("name") or family
        major = info.get("major")
        label = f"{name} {major}" if major else name
        if key is None or (family, key) not in ZABBIX_LANES:
            skipped.append((entry["host"], label))
            continue
        armed.append(entry)
        lanes.append((entry["host"], label, ZABBIX_LANES[(family, key)]))
    return armed, lanes, skipped


def hosts_in_lane(names: frozenset[str]) -> Callable[[Host], bool]:
    """A ``when`` predicate for one Ubuntu lane: is this host one of its names?

    The lane was chosen control-side from the release read, so the host's name is all
    the predicate needs: each suite's request is planned on every Ubuntu host and runs
    only on the hosts that suite was written for.
    """
    return lambda host: host.name in names


def _key_stream(key_text: str) -> io.BytesIO:
    """The fetched armored key as the stream ``apt.key`` reads.

    Built per host, the way the role builds its own: a stream is hashable but
    identity-compared, so a single module-level stream would be consumed by the first
    host to install it.
    """
    return io.BytesIO(key_text.encode("utf-8"))


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo
    # finally below; ``demo_ok`` makes a failed teardown honest -- apache.py.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # The release lane gate: one distribution read per target-family host, looked
        # up in the frozen ZABBIX_LANES table -- not probed against the host's own
        # package cache, because which suite the vendor publishes is the vendor's
        # business. ``inventory`` is armed from the gate's output, so the undo finally
        # below is never handed a host the gate refused.
        armed, lanes, skipped = await select_zabbix_lanes(entries)
        if skipped:
            print("\n== Skipped: no Zabbix 7.0 repository for this release ==")
            for host_name, release in skipped:
                print(f"{host_name}: {release}")
        if not armed:
            print(
                "\n== Skipped (no pin lane): no Ubuntu/RedHat host with a proven "
                "7.0 archive =="
            )
            return
        inventory = armed
        print("\n== Pin lane: the Zabbix 7.0 repository per host ==")
        for host_name, release, suite in lanes:
            print(f"{host_name}: {release} -> {suite or '$releasever'}")

        # The apt requests the deploy writes, grouped once here: a suite gets a request
        # only if some armed host actually runs it, so a single-lane inventory still
        # plans the one line it planned before.
        lane_requests = tuple(
            (suite, frozenset(name for name, _label, s in lanes if s == suite))
            for suite in ZABBIX_UBUNTU_SUITES
            if any(s == suite for _name, _label, s in lanes)
        )

        # Resolve the role's variables before any host is contacted. The overrides sit
        # above the inventory's mapping, so the example needs no inventory edit.
        vars_set = resolve_vars(
            ZabbixAgentVars, "zabbix_agent", inventory, overrides=ZABBIX_OVERRIDES
        )

        # Control-side IO, once for the whole inventory and ahead of both passes: the
        # armored vendor key. ``files.fetch_url`` is the helper the role's own factory
        # uses for this URL; the text is frozen here and the stream is built per host.
        key_text = await files.fetch_url(ZABBIX_KEY_URL)

        # The factory stays ``async def`` for its default ``repo``, which downloads this
        # key itself; with ``repo: "other"`` it has no IO left and returns directly.
        deploy_role = await zabbix_agent(vars_set)

        def deploy(host: Host):
            # The prerequisite, ahead of the role in the same deploy: the driver applies
            # each request before pulling the next one out of a wave, so the role's
            # package install already sees the repository this script just wrote.
            yield op(
                apt.key,
                name="Install the Zabbix repository key",
                src=_key_stream(key_text),
                dest=ZABBIX_KEYRING,
                keyid=ZABBIX_KEY_ID,
                sudo=True,
                when=is_ubuntu,
            )
            # One request per suite in play, each ``when``-guarded on the hosts that
            # suite was chosen for: this is where the lane table reaches the host.
            for suite, names in lane_requests:
                yield op(
                    apt.repo,
                    name=f"Add the Zabbix Ubuntu repository ({suite})",
                    src=zabbix_apt_line(suite),
                    filename=ZABBIX_APT_FILENAME,
                    update_cache=True,
                    sudo=True,
                    when=hosts_in_lane(names),
                )
            # The tool behind the role's SELinux read, from the release's own
            # repositories and before the vendor repo file exists, so nothing here can
            # shadow it. On a host that has it the request plans no change.
            yield op(
                dnf.packages,
                name="Install the SELinux policy tooling the role's read needs",
                packages=SELINUX_TOOLING,
                sudo=True,
                when=is_redhat,
            )
            yield op(
                dnf.repo,
                name="Add the Zabbix RHEL repository",
                src="zabbix",
                description="Zabbix Official Repository - $basearch",
                baseurl=ZABBIX_DNF_BASEURL,
                gpgcheck=False,
                sudo=True,
                when=is_redhat,
            )
            yield op(
                dnf.packages,
                name="Install the Zabbix agent packages from the vendor repository",
                packages=ZABBIX_PACKAGES,
                repos=(ZABBIX_REPO_ID,),
                sudo=True,
                when=is_redhat,
            )
            yield from scoped("zabbix_agent", deploy_role)(host)

        # Dry preview: one wave deep (parks at each family's release barrier).
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError), a
        # refused control-side fetch, or the role body's own gate: a scoped-out knob
        # (D11) or a RedHat release read with no numeric major version (D20) -- plus,
        # for an inventory that puts ``repo`` back to ``"zabbix"``, the (version,
        # codename) pair D4's frozen table has no key for.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass: runs whether the demo converged, raised or was cut
        # short. Same contract as the apache example's restore finally.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
