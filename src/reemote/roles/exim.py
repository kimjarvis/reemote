# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Exim role (migrated from ``geerlingguy.exim``).
#
# Installs and configures Exim (a Mail Transfer Agent) on Ubuntu and RHEL-family
# hosts: the family's own package (``exim4`` on Debian/Ubuntu, ``exim`` on EL),
# the ``lineinfile`` edits the role writes to that family's configuration file
# and the ``0644`` mode those tasks assert, the unit's running/enabled state, and
# the role's single ``restart exim`` handler. :func:`exim` is the whole task list
# -- ``tasks/main.yml`` plus ``handlers/main.yml`` -- and the role's variables are
# :class:`EximVars`, bound from the inventory entry's ``exim`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family -- the two the role
# actually runs on. The README leads with "RedHat/CentOS or Debian/Ubuntu", the CI
# matrix is ``rockylinux10``/``ubuntu2404``/``debian13``, and the role ships
# ``vars/Debian.yml`` and ``vars/RedHat.yml``; ``meta/main.yml``'s lone Ubuntu
# entry is Galaxy metadata, not the scope declaration. reemote's ``family``
# vocabulary has no ``Debian`` value, so the Debian branch of upstream's support
# is the ``"Ubuntu"`` one here (D1). There is no Alpine: no ``vars/Alpine.yml`` --
# upstream's ``include_vars`` would fail outright there -- no Alpine image in the
# matrix, no apk reference anywhere in the role. A host outside both families
# returns before its first ``yield`` -- no requests, no barriers, no log lines.
#
# Unlike the Postfix role, this one is *not* family-neutral: ``include_vars``
# picks a package name, a unit name and a configuration file per family, and the
# ``lineinfile`` loop that writes the two ``dc_*`` keys is Debian-only. Both are
# answered from a frozen table, so the stream itself differs by family -- two
# waves on a fresh Ubuntu host, one on a fresh RedHat one, because the only
# notifying tasks are the config edits and the RedHat play runs none of them by
# default:
#
# 0. :func:`install` + :func:`configure` + :func:`service` -- every request the
#    play held, in the play's order, closed by
#    ``checkpoint("configure done")``. The role has no ``register``/``when`` pair
#    and no probe between its tasks, so this role has no ``fact`` and no ``act``
#    barrier at all: the checkpoint is its only barrier.
# 1. :func:`handler` -- ``Restart exim4 (handler)`` on Ubuntu,
#    ``Restart exim (handler)`` on RedHat, only on the hosts the notification
#    selected. A converged Ubuntu host notifies nobody, the wave holds no
#    records, and the driver never appends it -- which is why the rerun is one
#    wave on both families.
#
# A ``dry`` preview stops at wave 0's checkpoint: it shows Ubuntu's four requests
# (package, two directives, mode) and RedHat's two (package, unit), and parks on
# ``barrier: configure done -> unknown until run``.
#
# :func:`exim` returns ``None``: no composing role in the corpus consumes an
# output, so there is no outputs dataclass (§17.2).
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the host-family guard is the body's opening ``if``, not a ``when=`` on
#   every request; upstream's ``Debian`` family is answered by reemote's
#   ``"Ubuntu"`` one, and Alpine -- which upstream never supported -- is dropped
#   by that guard.
# * D2: ``include_vars: "{{ ansible_facts.os_family }}.yml"`` becomes the frozen
#   :data:`FAMILIES` table, and the generic ``ansible.builtin.package`` task
#   becomes one request on the family's own manager (``apt.packages``/
#   ``dnf.packages``). ``host.family`` is inventory data, so the run-time
#   dispatch the play needed costs no ``LinuxDistribution`` fact barrier here.
#   Neither family gets a cache refresh: the role has no ``apt: update_cache``
#   task -- only molecule's ``pre_tasks`` do, and those are not the role.
# * D3: each ``lineinfile`` item becomes a
#   :func:`~reemote.modules.files.transform` request carrying a pure fixpoint --
#   replace the LAST line matching the item's ``regexp``, append when nothing
#   matches -- named for the directive it edits, so the three items of the role's
#   two tasks read as three honest lines instead of two upstream task names.
# * D4: the ``mode: 0644`` both tasks assert rides each transform *and* one
#   paired :func:`~reemote.modules.files.file` request. ``transform`` is
#   content-idempotent (it issues no install when the text already matches),
#   while Ansible's ``check_file_attrs`` counted a mode-only drift as ``changed``
#   and queued the handler, so the companion is notifying too. It is yielded
#   once, not once per task: two companions on one file could only ever differ by
#   the second reporting "no change" after the first converged the mode, so the
#   notification set is identical either way.
# * D5: ``when: ansible_facts.os_family == 'Debian'`` is not a ``when=``
#   predicate but a property of the family table -- :attr:`FamilyProfile.directives`
#   holds the two ``dc_*`` items for Ubuntu and nothing for RedHat. The
#   consequence is visible in the tree: an un-notifying RedHat pass has no
#   handler wave at all, even on a fresh host where the package installed and
#   the unit started, exactly as the play would have skipped its handler. The
#   tree's ``barrier: configure done -> N host(s) notified`` line counts the
#   wave's *changed* hosts -- the driver's coarse read -- so that fresh RedHat
#   pass prints ``1 host notified`` and still runs no restart; the notification
#   itself is :func:`notifying_names` through
#   :func:`~reemote.handlers.changed_hosts` (D9).
# * D6: ``when: exim_primary_hostname is defined`` and
#   ``when: exim_primary_hostname | length > 0`` become a plan-time emptiness
#   test on the resolved field -- ``is defined`` is automatic once pydantic
#   guarantees the default, and *emptiness* rather than blankness is what
#   ``| length > 0`` asked, so a whitespace-only value still writes its line. A
#   skipped task yields no request here rather than a skipped log marker. The
#   edit targets the family's ``exim_configuration_file`` just as upstream's
#   single task does, so on Debian the line lands in ``update-exim4.conf.conf``,
#   whose recognized keys are the ``dc_*`` ones; that is upstream's behavior, and
#   the role does not try to improve on it.
# * D7: ``lineinfile`` defaults to ``create: no`` -- a missing configuration file
#   made the task a silent ``file not present`` no-op, whereas ``transform(None)``
#   writes the file with the role's directives in it. The install precedes the
#   edits exactly as it does in the play, so the file is there; on a host where it
#   somehow is not, this role writes what the play would have written to an empty
#   file instead of skipping. (Same reliance as the Postfix role's D4.)
# * D8: ``ansible.builtin.service`` becomes
#   :func:`~reemote.modules.systemd.service` with the task's literal
#   ``state: started``/``enabled: True``. The upstream task hardcodes both, so --
#   unlike :class:`~reemote.roles.postfix.PostfixVars` -- no ``service_state``
#   variable is invented here; the play had no such knob to migrate.
# * D9: the handler's ``notify`` flush is an in-stream checkpoint. The transforms
#   and their mode companion are :func:`notifying_names`; the install and the
#   service task carry no ``notify`` upstream, so their names stay out of the
#   set. The handler has no ``when:`` of its own, so a host whose config changed
#   restarts unconditionally -- ``state: restarted`` on a unit the service task
#   has already started.
# * D10: the role ships no repository task, yet Exim is not in the base
#   repositories of RHEL-family distributions -- it comes from EPEL, which
#   upstream assumes is already enabled (its molecule image ships it). Nothing is
#   silently added here: a RedHat site either enables EPEL itself or composes
#   :func:`~reemote.roles.repo_epel.repo_epel` ahead of this role.
# """

import re
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint

# --- role constants (defaults/main.yml, vars/Debian.yml, vars/RedHat.yml) ----

#: ``exim_dc_eximconfig_configtype``: the main configuration type (D6).
DEFAULT_CONFIGTYPE = "internet"

#: ``exim_dc_localdelivery``: the transport for local mail delivery.
DEFAULT_LOCALDELIVERY = "mail_spool"

#: ``exim_primary_hostname``: empty means the task never runs (D6).
DEFAULT_PRIMARY_HOSTNAME = ""

#: The ``mode: 0644`` both ``lineinfile`` tasks assert on the file (D4).
CONFIG_MODE = "0644"

#: Upstream's Debian-only ``with_items`` list, in the play's order -- the order
#: the requests are yielded in, and the order a fresh host's tree reports them.
#: Carried by :attr:`FamilyProfile.directives`, which is what makes the task's
#: ``when: ansible_facts.os_family == 'Debian'`` a table entry, not a guard (D5).
DEBIAN_DIRECTIVES = ("dc_eximconfig_configtype", "dc_localdelivery")

#: The conditional task's directive, applied on both families.
PRIMARY_DIRECTIVE = "primary_hostname"

#: ``regexp: '^#?\s?primary_hostname'``, verbatim -- and deliberately looser than
#: the ``dc_*`` patterns: the optional ``#`` and space mean a commented, or even
#: commented-and-indented, ``# primary_hostname = localhost`` *is* a match, so the
#: edit replaces it rather than appending a second line.
PRIMARY_REGEXP = r"^#?\s?primary_hostname"

#: The install task's name; it never notifies, so it stays out of
#: :func:`notifying_names` (D9).
INSTALL_NAME = "Ensure exim is installed."

#: The shared mode companion of both ``lineinfile`` tasks (D4). Named -- and
#: notifying -- because Ansible counted a mode-only difference as ``changed`` and
#: queued the restart handler on it.
MODE_NAME = "Ensure exim configuration mode."

#: The service task's name, upstream's own; no ``notify``, so not notifying.
SERVICE_NAME = "Ensure exim is running."

#: The single notification read: the checkpoint that closes the play's task
#: list, whose report answers the handler's ``notify``.
CONFIG_CHECKPOINT = "configure done"


class EximVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``exim`` role mapping, so ``dc_localdelivery`` there sets
    :attr:`dc_localdelivery`. What the role's three variables are called
    upstream -- ``exim_dc_eximconfig_configtype``, ``exim_dc_localdelivery``,
    ``exim_primary_hostname`` -- is exactly the prefix-plus-field shape the
    resolver expects.

    The package name, the unit name and the configuration file are **not**
    fields: upstream derives all three per family in ``vars/<family>.yml``, so
    they are inventory-derived here (D2, D5) rather than overridable, and the
    README documents only these three variables.

    All three are free-form strings, exactly as the role treats them: Exim, not
    the role, is what judges ``internet`` against ``local`` or a hostname.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``exim_dc_eximconfig_configtype``: Debian's main configuration type.
    dc_eximconfig_configtype: str = DEFAULT_CONFIGTYPE
    #: ``exim_dc_localdelivery``: Debian's local-delivery transport.
    dc_localdelivery: str = DEFAULT_LOCALDELIVERY
    #: ``exim_primary_hostname``: the forced hostname; empty leaves it unset (D6).
    primary_hostname: str = DEFAULT_PRIMARY_HOSTNAME


@dataclass(frozen=True)
class FamilyProfile:
    """One family's whole ``vars/<family>.yml``, plus its manager.

    This is upstream's ``include_vars`` dispatch, frozen: the package to install,
    the unit to start, the file to edit, and -- the reason a table rather than
    four constants -- the directives that file owns. The ``dc_*`` pair exists only
    in Debian's ``update-exim4.conf.conf``, so it is Debian's row alone (D5).
    """

    installer: Callable[..., Any]
    package: str
    daemon: str
    config_file: str
    directives: tuple[str, ...]


#: The two supported families; anything else (Alpine) never reaches a request
#: (D1).
FAMILIES: dict[str, FamilyProfile] = {
    "Ubuntu": FamilyProfile(
        installer=apt.packages,
        package="exim4",
        daemon="exim4",
        config_file="/etc/exim4/update-exim4.conf.conf",
        directives=DEBIAN_DIRECTIVES,
    ),
    "RedHat": FamilyProfile(
        installer=dnf.packages,
        package="exim",
        daemon="exim",
        config_file="/etc/exim/exim.conf",
        # No ``dc_*`` keys on EL -- upstream's loop is Debian-only (D5).
        directives=(),
    ),
}

#: One resolved ``lineinfile`` item: the task's directive name (the request
#: name's ingredient) and the stable pure transform the request carries.
ConfigEdit = tuple[str, Callable[[str | None], str]]


@dataclass(frozen=True)
class EximPlan:
    """One host's resolved targets, built by :func:`configure_plan`.

    Every value the stream needs -- the manager, the package, the file, the
    directives with their frozen transforms, the unit and its mode -- is decided
    before the first request, so every stage is a pure function of this one
    frozen object. :attr:`edits` is the empty tuple on a default RedHat host,
    which is what leaves that host with no notifying request (D5).
    """

    installer: Callable[..., Any]
    package: str
    daemon: str
    config_file: str
    edits: tuple[ConfigEdit, ...]


# --- pure helpers ------------------------------------------------------------


def directive_regexp(directive: str) -> str:
    """The loop item's ``regexp: "^<directive>"``, built as Jinja did.

    Anchored at the name alone -- no separator, unlike Postfix's
    ``"^{{ directive }} ="`` -- so ``dc_eximconfig_configtype`` matches only
    where the key starts a line, and a leading ``#`` does not.
    """
    return f"^{directive}"


def directive_line(directive: str, value: str) -> str:
    """The loop item's ``line: "dc_x='{{ value }}'"`` -- Debian's quoted form."""
    return f"{directive}='{value}'"


def primary_line(value: str) -> str:
    """``line: "primary_hostname={{ exim_primary_hostname }}"`` -- unquoted.

    Exim's own syntax, which is what the RedHat file reads; the spacing the
    stock file uses (``primary_hostname = localhost``) is not reproduced,
    because upstream's line is not written that way.
    """
    return f"{PRIMARY_DIRECTIVE}={value}"


def config_name(directive: str) -> str:
    """The stable name of one configuration edit -- the ``notify`` channel.

    Upstream spread these across two tasks ("Configure exim (Debian only)." and
    "Configure primary_hostname (if set)."); one per-directive name keeps the
    tree honest about which line moved (D3).
    """
    return f"Configure exim ({directive})."


def lineinfile_transform(regexp: str, line: str) -> Callable[[str | None], str]:
    """Ansible ``lineinfile {regexp, line, state: present}`` as a pure transform.

    The contract of ``lineinfile``'s ``present`` branch with a ``regexp`` and no
    ``first_match_only``: the module scans every line and keeps the *last* match,
    so exactly that one line is replaced and earlier matches stay. When nothing
    matches, the line is appended. A matched line already equal to ``line``
    writes nothing (and never reflows the file), which is the module's own
    exact-line idempotence, and the result is a fixpoint:
    ``transform(transform(x)) == transform(x)``.

    ``None`` -- the file absent -- produces the file with the line in it (D7).
    """
    pattern = re.compile(regexp)

    def transform(current: str | None) -> str:
        text = current if current is not None else ""
        lines = text.splitlines()
        last = None
        for index, candidate in enumerate(lines):
            if pattern.search(candidate):
                last = index
        if last is not None:
            if lines[last] == line:
                return text
            lines[last] = line
        else:
            lines.append(line)
        return "\n".join(lines) + "\n"

    return transform


def configure_plan(v: EximVars, family: str) -> EximPlan:
    """Freeze every read the stream needs, answered from the family's table.

    The ``lineinfile`` items become stable pure transforms built once per host
    here, so the callables the requests carry survive the wave's hashing. The
    directive order is upstream's -- the family's ``dc_*`` pair, then the
    conditional ``primary_hostname`` -- so the tree order is too.
    """
    profile = FAMILIES[family]
    values = {
        "dc_eximconfig_configtype": v.dc_eximconfig_configtype,
        "dc_localdelivery": v.dc_localdelivery,
    }
    edits: list[ConfigEdit] = [
        (
            directive,
            lineinfile_transform(
                directive_regexp(directive),
                directive_line(directive, values[directive]),
            ),
        )
        for directive in profile.directives
    ]
    if v.primary_hostname:
        edits.append(
            (
                PRIMARY_DIRECTIVE,
                lineinfile_transform(PRIMARY_REGEXP, primary_line(v.primary_hostname)),
            )
        )
    return EximPlan(
        installer=profile.installer,
        package=profile.package,
        daemon=profile.daemon,
        config_file=profile.config_file,
        edits=tuple(edits),
    )


def notifying_names(plan: EximPlan) -> tuple[str, ...]:
    """Every request name that queues ``restart exim``.

    Enumerated from the same frozen plan the deploy was built from, so the
    notification set matches the requests exactly: whichever config edits the
    family and the variables produced, plus their shared mode companion (D4).
    The install and the service task have no ``notify`` upstream, so their names
    are deliberately absent (D9) -- and on a default RedHat host the set is
    empty, which is the whole of that family's one-wave shape (D5).
    """
    names = [config_name(directive) for directive, _transform in plan.edits]
    if plan.edits:
        names.append(MODE_NAME)
    return tuple(names)


# --- helper deploys ----------------------------------------------------------


def install(plan: EximPlan) -> Deploy:
    """``tasks/main.yml`` task 2: the package, on the family's manager (D2).

    ``exim4`` on Debian/Ubuntu, ``exim`` on EL -- the name ``include_vars``
    resolved. Both managers are fact-gated on their installed-packages read, so
    the request reports ``changed`` only when Exim really installs, which is what
    keeps a converged rerun's tree free of a spurious install line.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            plan.installer,
            name=INSTALL_NAME,
            packages=(plan.package,),
            sudo=True,
        )

    return deploy


def configure(plan: EximPlan) -> Deploy:
    """``tasks/main.yml`` tasks 3 and 4: the ``lineinfile`` edits and their mode.

    One :func:`~reemote.modules.files.transform` per item -- the family's
    ``dc_*`` pair and then ``primary_hostname``, in the play's order, each
    carrying the fixpoint built for its own ``regexp``/``line`` pair -- then the
    :func:`~reemote.modules.files.file` companion that converges the ``mode:
    0644`` both tasks asserted (D4). Every request here notifies; a RedHat host
    running none of them yields nothing at all (D5).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for directive, transform in plan.edits:
            yield op(
                files.transform,
                name=config_name(directive),
                path=plan.config_file,
                transform=transform,
                mode=CONFIG_MODE,
                sudo=True,
            )
        if plan.edits:
            yield op(
                files.file,
                name=MODE_NAME,
                path=plan.config_file,
                mode=CONFIG_MODE,
                sudo=True,
            )

    return deploy


def service(plan: EximPlan) -> Deploy:
    """``tasks/main.yml`` task 5: the unit's running and enabled state (D8).

    ``state: started``/``enabled: True`` are the task's literals, so both are
    passed as constants on the family's own unit name. The request never
    notifies -- upstream's service task carries no ``notify``, and Ansible
    flushes handlers at the end of the play anyway, after this task has run.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            systemd.service,
            name=SERVICE_NAME,
            service=plan.daemon,
            running=True,
            enabled=True,
            sudo=True,
        )

    return deploy


def handler(plan: EximPlan, notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart exim``.

    A ``service``-bodied handler, so the :func:`~reemote.handlers.restart_handler`
    factory applies, on the family's unit -- ``exim4`` or ``exim``, which is why
    the request's own name differs by family too. It carries no ``when:`` gate
    (D9), and an empty ``notified`` set yields no request -- the converged no-op
    Ansible's un-notified handler gives for free. ``restarted`` always reports
    changed, faithful to Ansible.
    """
    return restart_handler(notified, plan.daemon)


# --- the role ----------------------------------------------------------------


def exim(v: VarsSet[EximVars]) -> Deploy:
    """Install and configure Exim on Ubuntu and RedHat hosts, and run its handler.

    Args:
        v: The role's resolved variables, one :class:`EximVars` per host
            (``resolve_vars(EximVars, "exim", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns ``None`` for every
        host it runs -- no composing role in the corpus consumes an output
        (§17.2).

    Raises:
        ValueError: A role variable is invalid -- a typoed role-mapping key, or a
            value that is not a string. Each is raised by
            :func:`~reemote.rolevars.resolve_vars` while the inventory is
            resolved, before any host is contacted. The deploy body raises
            nothing of its own: the role has no ``act`` barrier whose ``Result``
            it would have to interpret.
        CommandError: A request of the wave fails on the host -- a refused
            ``apt-get install exim4`` (an un-enabled EPEL does exactly this on
            EL, D10), a ``systemctl`` the unit rejects. The driver propagates the
            typed error (with ``HostConnectionError`` and ``PrivilegeError`` for
            the transport and elevation failures) and closes every host in its
            own ``finally``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in FAMILIES:
            return None
        plan = configure_plan(hv, host.family)

        # Wave 0: the play's tasks in the play's order. No barrier sits between
        # them because the role reads nothing between them -- no register, no
        # probe, no stat loop.
        yield from install(plan)(host)
        yield from configure(plan)(host)
        yield from service(plan)(host)

        # The handler notification read. The checkpoint must immediately follow
        # the stage it reports on, and the requests above are that stage.
        report = yield checkpoint(CONFIG_CHECKPOINT)

        # Wave 1 (conditional): the restart, only on the hosts a notifying
        # request changed. Where nothing notifies -- a converged Ubuntu host, or
        # any default RedHat host -- no request is built and the wave is never
        # appended, which is the one-wave case (D5, D9).
        notified = changed_hosts(report, notifying_names(plan))
        yield from handler(plan, notified)(host)

        return None

    return deploy


__all__ = [
    "EximVars",
    "exim",
]
