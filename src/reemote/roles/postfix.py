# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Postfix role (migrated from ``geerlingguy.postfix``).
#
# Installs and configures Postfix on Ubuntu and RHEL-family hosts: the one
# ``postfix`` package, the two ``main.cf`` directives the role's
# ``lineinfile`` loop writes (``inet_interfaces`` and ``inet_protocols``) and
# the ``0644`` mode that same task asserts, the unit's running/enabled state,
# and the role's single ``restart postfix`` handler. :func:`postfix` is the
# whole task list -- ``tasks/main.yml`` plus ``handlers/main.yml`` -- and the
# role's variables are :class:`PostfixVars`, bound from the inventory entry's
# ``postfix`` role mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family -- the two the
# role actually runs on. ``meta/main.yml`` lists Debian and Ubuntu, the README
# leads with "RedHat/CentOS or Debian/Ubuntu", the CI matrix is
# ``rockylinux9``/``ubuntu2404``/``debian12``, and every task is
# family-neutral (the generic ``package`` module, one config file both
# families ship at the same path). reemote's ``family`` vocabulary has no
# ``Debian`` value, so the Debian branch of upstream's support is the
# ``"Ubuntu"`` one here (D1). There is no Alpine: no ``setup-Alpine.yml``, no
# Alpine image in the matrix, no apk reference anywhere in the role. A host
# outside both families returns before its first ``yield`` -- no requests, no
# barriers, no log lines.
#
# The stream carries two waves on a fresh host and one on a converged one
# (design doc section 5.7), and the shape is identical on both families:
#
# 0. :func:`install` + :func:`configure` + :func:`service` -- every request
#    the play held, in the play's order, closed by
#    ``checkpoint("configure done")``. The role has no ``register``/``when``
#    pair and no probe between its tasks, so this role has no ``fact`` and no
#    ``act`` barrier at all: the checkpoint is its only barrier.
# 1. :func:`handler` -- ``Restart postfix (handler)``, only on the hosts the
#    notification selected. A converged host notifies nobody, the wave holds
#    no records, and the driver never appends it -- which is why the rerun is
#    one wave.
#
# A ``dry`` preview stops at wave 0's checkpoint, so it shows the five
# requests and parks on ``barrier: configure done -> unknown until run``.
#
# :func:`postfix` returns ``None``: no composing role in the corpus consumes
# an output, so there is no outputs dataclass (§17.2).
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the host-family guard is the body's opening ``if``, not a ``when=`` on
#   every request; upstream's ``Debian`` platform is answered by reemote's
#   ``"Ubuntu"`` family, and Alpine -- which upstream never supported -- is
#   dropped by that guard.
# * D2: the generic ``ansible.builtin.package`` task becomes one request on
#   the family's own manager, ``apt.packages`` on Ubuntu and ``dnf.packages``
#   on RedHat, chosen from a frozen table. ``host.family`` is inventory data,
#   so no ``LinuxDistribution`` fact barrier is needed -- the one the role's
#   own play needed only because it dispatched at run time. Neither family
#   gets a cache refresh: upstream has no ``apt: update_cache`` task, and the
#   ``apt-get install`` the operation runs refreshes what it needs.
# * D3: each ``lineinfile`` item becomes a
#   :func:`~reemote.modules.files.transform` request carrying a pure fixpoint
#   -- replace the LAST line matching the task's ``^<directive> =`` regexp,
#   append when nothing matches -- named for the directive it edits, because
#   the two loop items share one Ansible task name and the tree is more honest
#   per line. The task's ``mode: "0644"`` rides the transform *and* a paired
#   :func:`~reemote.modules.files.file` request: ``transform`` is
#   content-idempotent (it issues no install when the text already matches),
#   while Ansible's ``check_file_attrs`` counted a mode-only drift as
#   ``changed`` and queued the handler. The companion is therefore notifying
#   too.
# * D4: ``lineinfile`` defaults to ``create: no`` -- a missing ``main.cf`` made
#   the task a silent ``file not present`` no-op, whereas ``transform(None)``
#   would create the file with the two directives. The install precedes the
#   edits exactly as it does in the play, so the file is there; on a host
#   where it somehow is not, this role writes what the play would have
#   written to an empty file instead of skipping. (Same reliance as the
#   PostgreSQL role's ``configure``, whose conf file ``initdb`` created.)
# * D5: ``ansible.builtin.service`` becomes
#   :func:`~reemote.modules.systemd.service`, whose ``running``/``enabled``
#   pair is the fact-gated form of the task; both target families ship systemd,
#   and reemote models no SysV fallback. ``state: restarted``/``reloaded`` map
#   to the operation's ``restarted``/``reloaded`` verbs, which -- like
#   Ansible's service module -- are stateless and always report changed.
# * D6: the handler's ``notify`` flush is an in-stream checkpoint. The two
#   transforms and their mode companion are :func:`notifying_names`; the
#   install and the service task carry no ``notify`` upstream, so their names
#   stay out of the set. The handler has no ``when:`` of its own -- unlike the
#   ClamAV role, a ``postfix_service_state: stopped`` host whose config changed
#   still restarts (and therefore starts) postfix, faithful to upstream.
# * D7: ``postfix_config_file`` stays a variable, not a per-family constant:
#   upstream's default is the one path both families use, and overriding it is
#   the documented knob it is.
# * D8: upstream's one family-specific behavior -- ``postfix_inet_protocols:
#   ipv4`` -- lives in ``molecule/default/converge.yml`` as a RedHat
#   ``set_fact``, not in the role, so it is not baked in here: the role default
#   is upstream's ``all`` on both families. A RedHat site without IPv6 sets the
#   variable in its own inventory mapping instead.
# """

import re
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint

# --- role constants (defaults/main.yml, both target families) ----------------

#: The one package the role installs, on both families.
PACKAGE = "postfix"

#: The unit both the service task and the handler act on -- no instance name,
#: and no unit file of this role's own, so no ``daemon_reload`` anywhere.
DAEMON = "postfix"

#: ``postfix_config_file``: the ``main.cf`` the ``lineinfile`` loop edits (D7).
CONFIG_FILE = "/etc/postfix/main.cf"

#: The ``mode: "0644"`` the same task asserts on the file (D3).
CONFIG_MODE = "0644"

#: The two directives, in the order the task's ``with_items`` list holds them:
#: the order the requests are yielded in, and the order a fresh host's tree
#: reports them.
DIRECTIVES = ("inet_interfaces", "inet_protocols")

#: ``postfix_inet_interfaces`` / ``postfix_inet_protocols``.
DEFAULT_INET_INTERFACES = "localhost"
DEFAULT_INET_PROTOCOLS = "all"

#: The install task's name; it never notifies, so it stays out of
#: :func:`notifying_names` (D6).
INSTALL_NAME = "Ensure postfix is installed."

#: The paired mode companion of the ``lineinfile`` loop (D3). Named -- and
#: notifying -- because Ansible counted a mode-only difference as ``changed``
#: and queued the restart handler on it.
MODE_NAME = "Ensure postfix configuration mode."

#: The service task's name; no ``notify`` upstream, so not notifying.
SERVICE_NAME = "Ensure postfix is started and enabled at boot."

#: The single notification read: the checkpoint that closes the play's task
#: list, whose report answers the handler's ``notify``.
CONFIG_CHECKPOINT = "configure done"


class PostfixVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``postfix`` role mapping, so ``inet_protocols`` there
    sets :attr:`inet_protocols` (that is how a RedHat site reproduces
    upstream's CI override, D8). The two directive fields are free-form
    strings, exactly as the role treats them: Postfix, not the role, is what
    validates ``loopback-only`` against ``all`` or an address list.

    Sequences are ``tuple``, never ``list``: the model is frozen and hashable,
    and a value that reaches :func:`~reemote.core.op` must hash (design doc
    section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``postfix_config_file``: the ``main.cf`` to edit (D7).
    config_file: str = CONFIG_FILE
    #: ``postfix_service_state``: the service verb. ``started``/``stopped`` are
    #: the fact-gated pair, ``restarted``/``reloaded`` the stateless ones.
    service_state: Literal["started", "stopped", "restarted", "reloaded"] = "started"
    #: ``postfix_service_enabled``: whether the unit is enabled at boot.
    service_enabled: bool = True
    #: ``postfix_inet_interfaces``: the ``inet_interfaces`` value.
    inet_interfaces: str = DEFAULT_INET_INTERFACES
    #: ``postfix_inet_protocols``: the ``inet_protocols`` value (D8).
    inet_protocols: str = DEFAULT_INET_PROTOCOLS


@dataclass(frozen=True)
class FamilyProfile:
    """One family's package manager -- its whole per-family table.

    Postfix ships no ``vars/<Family>.yml`` and no ``include_vars`` dispatch:
    the package name, the config path and the directives are the same
    everywhere, so the only per-family fact left is which manager installs it
    (D2).
    """

    installer: Callable[..., Any]


#: The two supported families; anything else (Alpine) never reaches a request
#: (D1).
FAMILIES: dict[str, FamilyProfile] = {
    "Ubuntu": FamilyProfile(installer=apt.packages),
    "RedHat": FamilyProfile(installer=dnf.packages),
}

#: One resolved ``lineinfile`` item: the task's directive name (the request
#: name's ingredient) and the stable pure transform the request carries.
ConfigEdit = tuple[str, Callable[[str | None], str]]


@dataclass(frozen=True)
class PostfixPlan:
    """One host's resolved targets, built by :func:`configure_plan`.

    Every value the stream needs -- the manager, the file, the two directive
    edits with their frozen transforms, the unit and its state -- is decided
    before the first request, so every stage is a pure function of this one
    frozen object.
    """

    installer: Callable[..., Any]
    config_file: str
    daemon: str
    service_state: str
    service_enabled: bool
    edits: tuple[ConfigEdit, ...]


# --- pure helpers ------------------------------------------------------------


def directive_regexp(directive: str) -> str:
    """The task's ``regexp: "^{{ item.name }} ="``, built as Jinja did.

    Anchored at the start of the line with the `` =`` separator kept, so a
    commented-out ``#inet_interfaces = localhost`` -- which both distros' stock
    ``main.cf`` files carry in their documentation blocks -- is *not* a match,
    and the directive is appended rather than uncommented. That is upstream's
    behavior, not a reemote deviation.
    """
    return f"^{directive} ="


def directive_line(directive: str, value: str) -> str:
    """The task's ``line: "{{ item.name }} = {{ item.value }}"``."""
    return f"{directive} = {value}"


def config_name(directive: str) -> str:
    """The stable name of one ``main.cf`` edit -- the ``notify`` channel."""
    return f"Update Postfix configuration ({directive})."


def lineinfile_transform(regexp: str, line: str) -> Callable[[str | None], str]:
    """Ansible ``lineinfile {regexp, line, state: present}`` as a pure transform.

    The contract of ``lineinfile``'s ``present`` branch with a ``regexp`` and no
    ``first_match_only``: the module scans every line and keeps the *last*
    match, so exactly that one line is replaced and earlier matches stay. When
    nothing matches, the line is appended. A matched line already equal to
    ``line`` writes nothing (and never reflows the file), which is the module's
    own exact-line idempotence, and the result is a fixpoint:
    ``transform(transform(x)) == transform(x)``.

    ``None`` -- the file absent -- produces the file with the line in it (D4).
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


def configure_plan(v: PostfixVars, family: str) -> PostfixPlan:
    """Freeze every read the stream needs, answered from the family's table.

    The two ``lineinfile`` items become stable pure transforms built once per
    host here, so the callables the requests carry survive the wave's hashing.
    The directive order is upstream's, so the tree order is too.
    """
    values = {
        "inet_interfaces": v.inet_interfaces,
        "inet_protocols": v.inet_protocols,
    }
    return PostfixPlan(
        installer=FAMILIES[family].installer,
        config_file=v.config_file,
        daemon=DAEMON,
        service_state=v.service_state,
        service_enabled=v.service_enabled,
        edits=tuple(
            (
                directive,
                lineinfile_transform(
                    directive_regexp(directive),
                    directive_line(directive, values[directive]),
                ),
            )
            for directive in DIRECTIVES
        ),
    )


def notifying_names(plan: PostfixPlan) -> tuple[str, ...]:
    """Every request name that queues ``restart postfix``.

    Enumerated from the same frozen plan the deploy was built from, so the
    notification set matches the requests exactly: the two directive edits and
    their mode companion (D3, D6). The install and the service task have no
    ``notify`` upstream, so their names are deliberately absent.
    """
    names = [config_name(directive) for directive, _transform in plan.edits]
    names.append(MODE_NAME)
    return tuple(names)


# --- helper deploys ----------------------------------------------------------


def install(plan: PostfixPlan) -> Deploy:
    """``tasks/main.yml`` task 1: the package, on the family's manager (D2).

    Both managers are fact-gated on their installed-packages read, so the
    request reports ``changed`` only when Postfix really installs -- which is
    what keeps a converged rerun's tree free of a spurious install line, even
    though nothing here gates on the install's result the way ClamAV's
    freshclam run does.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            plan.installer,
            name=INSTALL_NAME,
            packages=(PACKAGE,),
            sudo=True,
        )

    return deploy


def configure(plan: PostfixPlan) -> Deploy:
    """``tasks/main.yml`` task 2: the ``lineinfile`` loop and its mode.

    One :func:`~reemote.modules.files.transform` per ``with_items`` element --
    two requests, in the loop's order, each carrying the fixpoint built for its
    own ``regexp``/``line`` pair -- then the :func:`~reemote.modules.files.file`
    companion that converges the ``mode: 0644`` the same task asserts (D3). All
    three notify.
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
        yield op(
            files.file,
            name=MODE_NAME,
            path=plan.config_file,
            mode=CONFIG_MODE,
            sudo=True,
        )

    return deploy


def service(plan: PostfixPlan) -> Deploy:
    """``tasks/main.yml`` task 3: the unit's running and enabled state (D5).

    The ``state:`` variable selects the verbs the same way the ClamAV role's
    service tasks do; ``enabled`` is the second half of the upstream task. The
    request never notifies -- upstream's service task carries no ``notify``,
    and Ansible flushes handlers at the end of the play anyway, after this task
    has run.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        state = plan.service_state
        yield op(
            systemd.service,
            name=SERVICE_NAME,
            service=plan.daemon,
            running=state != "stopped",
            restarted=state == "restarted",
            reloaded=state == "reloaded",
            enabled=plan.service_enabled,
            sudo=True,
        )

    return deploy


def handler(plan: PostfixPlan, notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart postfix``.

    A ``service``-bodied handler, so the :func:`~reemote.handlers.restart_handler`
    factory applies. It carries no ``when:`` gate (D6), and an empty
    ``notified`` set yields no request -- the converged no-op Ansible's
    un-notified handler gives for free. ``restarted`` always reports changed,
    faithful to Ansible.
    """
    return restart_handler(notified, plan.daemon)


# --- the role ----------------------------------------------------------------


def postfix(v: VarsSet[PostfixVars]) -> Deploy:
    """Install and configure Postfix on Ubuntu and RedHat hosts, and run its handler.

    Args:
        v: The role's resolved variables, one :class:`PostfixVars` per host
            (``resolve_vars(PostfixVars, "postfix", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns ``None`` for
        every host it runs -- no composing role in the corpus consumes an
        output (§17.2).

    Raises:
        ValueError: A role variable is invalid -- an unknown ``service_state``,
            a typoed role-mapping key, or a directive value that is not a
            string. Each is raised by :func:`~reemote.rolevars.resolve_vars`
            while the inventory is resolved, before any host is contacted. The
            deploy body raises nothing of its own: the role has no ``act``
            barrier whose ``Result`` it would have to interpret.
        CommandError: A request of the wave fails on the host -- a refused
            ``apt-get install postfix``, a ``systemctl`` the unit rejects. The
            driver propagates the typed error (with ``HostConnectionError`` and
            ``PrivilegeError`` for the transport and elevation failures) and
            closes every host in its own ``finally``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in FAMILIES:
            return None
        plan = configure_plan(hv, host.family)

        # Wave 0: the play's three tasks in the play's order. No barrier sits
        # between them because the role reads nothing between them -- no
        # register, no probe, no stat loop.
        yield from install(plan)(host)
        yield from configure(plan)(host)
        yield from service(plan)(host)

        # The handler notification read. The checkpoint must immediately follow
        # the stage it reports on, and the five requests above are that stage.
        report = yield checkpoint(CONFIG_CHECKPOINT)

        # Wave 1 (conditional): the restart, only on the hosts a notifying
        # request changed. On a converged host the set is empty, no request is
        # built and the wave is never appended -- one wave on the rerun (D6).
        notified = changed_hosts(report, notifying_names(plan))
        yield from handler(plan, notified)(host)

        return None

    return deploy


__all__ = [
    "PostfixVars",
    "postfix",
]
