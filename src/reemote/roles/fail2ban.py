# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The fail2ban role (migrated from ``robertdebock.ansible-role-fail2ban``).
#
# Installs and configures fail2ban on Ubuntu and RedHat hosts: the distro
# package (plus ``fail2ban-firewalld`` on RedHat), the ``ini_file`` option
# loops into ``/etc/fail2ban/fail2ban.local``, ``/etc/fail2ban/jail.local``
# and ``/etc/fail2ban/action.d/<action>.local``, the ``/var/log/auth.log``
# touch-if-absent, the service's started/enabled state, and the role's single
# ``Restart fail2ban`` handler. :func:`fail2ban` is the whole task list, and
# :class:`Fail2banVars` is ``defaults/main.yml`` (with the ``vars/main.yml``
# base lists folded in), bound from the inventory entry's ``fail2ban`` role
# mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families (the
# ``meta/main.yml`` platform list, minus the opt-in ``filter.d`` copy branch,
# which is scoped out; see D9). The role ships no ``vars/<OS>.yml`` dispatch
# -- the package list is the one variable that branches by family, and it
# freezes into the two constant tables below.
#
# The stream is two waves, **plus one ahead of them while the sender default
# must be read** (design doc section 5):
#
# (0) when :attr:`Fail2banVars.sender` is null, a ``fact(HostFqdn)`` barrier --
#     the role's ``root@{{ ansible_facts['fqdn'] }}`` default, and the only
#     read the play took between tasks (D2). A host whose sender is set parks
#     on nothing here, so the wave count is host-dependent.
# 1 :func:`install` (one package request) and :func:`configure` (the ini
#     writes with their paired mode convergences, the auth-log file, the
#     service state) share one request stream -- the driver applies each
#     request before pulling the next, so the packages really are installed
#     when the first ``jail.local`` option lands -- closed by
#     ``checkpoint("configure done")``, which *is* the tasks' ``notify``.
# 2 :func:`handler` -- ``Restart fail2ban (handler)``, only on the hosts that
#     checkpoint selected.
#
# ``assert.yml``'s ten gates (``run_once``/``delegate_to: localhost``) need no
# play at all here: they are pydantic types, :data:`~typing.Literal` fields and
# field validators, so a bad variable raises while the inventory is resolved,
# before any host is contacted (D8).
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the host-family guard is the body's opening ``if``: a host outside
#   the ``"Ubuntu"`` and ``"RedHat"`` families returns before it yields
#   anything, so it emits no requests, no barriers and no log lines.
# * **D2** ``ansible_facts['fqdn']`` becomes a :class:`~reemote.modules.server.
#   HostFqdn` fact barrier -- ``server.Hostname`` is the baseline's
#   ``uname -n``, which is the *short* name -- and the barrier runs only when
#   ``sender`` is unset, so a host with an explicit sender costs no wave. If
#   the guarded probe still answers nothing (both spellings failed), the
#   sender falls back to ``root@localhost``; the role would have rendered the
#   bare ``root@``.
# * **D3** ``vars/main.yml``'s ``fail2ban_base_configuration`` /
#   ``fail2ban_base_jail_configuration`` become pure functions of the resolved
#   variables; the user lists append after the base entries, exactly as the
#   role's ``base + user`` loops do, and a repeated option keeps the role's
#   last-write-wins behaviour.
# * **D4** ``community.general.ini_file`` becomes
#   :func:`~reemote.modules.files.ini_option`, whose idempotence is
#   content-only, paired with one :func:`~reemote.modules.files.file` request
#   per managed file to converge the ``mode: 0640`` drift an owner-only
#   content match would miss (the same pairing ``files.transform`` uses in
#   ``apache``). Both halves carry the task's ``notify``.
# * **D5** the ``stat`` + conditional ``file: state=touch`` pair becomes the
#   single fact-gated :func:`~reemote.modules.files.file` request: it creates
#   and modes a missing ``/var/log/auth.log`` like the role, but *converges*
#   the mode on an existing file the role would have left alone. The path
#   stays literal on both families (the role manages ``auth.log`` on RedHat
#   too, where the distro logs to ``secure``); an existing file's mtime is
#   never refreshed, which the role's plain ``touch`` branch also avoids.
# * **D6** the handler is the in-stream recipe -- ``checkpoint("configure
#   done")``, :func:`~reemote.handlers.changed_hosts` over the notifying names,
#   :func:`~reemote.handlers.service_handler` with ``action="restarted"``. The
#   package install, the auth-log request and the final service task carry no
#   ``notify`` in the role, so their names are absent from the set;
#   ``restarted`` always reports changed, faithful to Ansible's service
#   module.
# * **D7** ``fail2ban_ignoreips`` defaults to the one-element list
#   ``["127.0.0.1/8 ::1"]`` -- a space inside a string the role then joins
#   with spaces. It becomes the tuple ``("127.0.0.1/8", "::1")``; the joined
#   ``ignoreip`` value written to ``jail.local`` is byte-identical either way.
# * **D8** ``tasks/assert.yml`` disappears into the model: the loglevel and
#   ignoreself enums are :data:`~typing.Literal` fields, ``bantime``/
#   ``findtime``/``maxretry`` carry the ``>= -1 and != 0`` / ``> 0`` / ``> 0``
#   validators, and the per-item ``is string`` gates are pydantic types. A bad
#   value raises ``ValidationError`` (a ``ValueError``) before any host is
#   contacted, not after the install.
# * **D9** the opt-in ``fail2ban_filterd_path`` copy-into-``filter.d`` branch
#   is scoped out by agreement: reemote has no directory-copy operation, and
#   the feature is off unless a playbook names a source tree. The variable is
#   carried as the inert :attr:`Fail2banVars.filterd_path` so an existing
#   inventory still binds.
# * **D10** the RedHat default package list is ``("fail2ban",
#   "fail2ban-firewalld")``, not the role's single ``fail2ban``: Enterprise
#   Linux 10 ships no ``iptables`` binary, so the stock banaction needs the
#   firewalld integration to be functional. ``packages`` overrides on either
#   family.
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..modules.server import HostFqdn
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint, fact

# --- role constants (defaults/main.yml + vars/main.yml, both target families) ---

#: ``vars/main.yml``'s ``fail2ban_packages``, split by family: the role's
#: ``package`` task runs on both, and only EL10 needs the firewalld
#: integration package for its default banaction to work (D10).
UBUNTU_PACKAGES = ("fail2ban",)
REDHAT_PACKAGES = ("fail2ban", "fail2ban-firewalld")

#: ``vars/main.yml``'s ``fail2ban_service``.
SERVICE = "fail2ban"

#: The three ``ini_file`` destinations and the ``stat``/``touch`` target.
FAIL2BAN_LOCAL = "/etc/fail2ban/fail2ban.local"
JAIL_LOCAL = "/etc/fail2ban/jail.local"
ACTION_DIR = "/etc/fail2ban/action.d"
AUTH_LOG = "/var/log/auth.log"

#: The ``mode: "0640"`` every ``ini_file`` item and the touch task set.
CONFIG_MODE = "0640"

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")


# --- variables ---------------------------------------------------------------


class IniSetting(BaseModel):
    """One ``ini_file`` loop item: an ``{section, option, value}`` triple.

    An item of ``fail2ban_configuration`` or ``fail2ban_jail_configuration``.
    Frozen and hashable so the containing model reaches :func:`~reemote.core.
    op` through a request argument; the role's ``is string`` assert gates are
    the field types, and an empty section or option is a typo, not a value
    (D8).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    section: str
    option: str
    value: str

    @field_validator("section", "option")
    @classmethod
    def _nonempty_key(cls, value: str) -> str:
        """An empty section or option names no ini key."""
        if not value:
            raise ValueError("an ini setting needs a non-empty section and option")
        return value


class ActionSetting(IniSetting):
    """An item of ``fail2ban_action_configurations``: the triple plus its action.

    ``item.action`` picks the ``/etc/fail2ban/action.d/<action>.local`` file
    the task writes into, exactly as the role's ``{{ item.action }}.local``
    path template does.
    """

    action: str

    @field_validator("action")
    @classmethod
    def _action_required(cls, value: str) -> str:
        """An empty action name would address ``action.d/.local``."""
        if not value:
            raise ValueError("an action setting needs an action name")
        return value


class Fail2banVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``fail2ban`` role mapping, so ``bantime`` there sets
    :attr:`bantime`. Every Ansible default is carried over, including the
    inert :attr:`filterd_path` (D9).

    Sequences are ``tuple``, never ``list``: the model is frozen and hashable,
    and a value that reaches :func:`~reemote.core.op` must hash (design doc
    section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``fail2ban_loglevel``: the assert's closed set, as a Literal (D8).
    loglevel: Literal["CRITICAL", "ERROR", "WARNING", "NOTICE", "INFO", "DEBUG"] = "INFO"
    #: ``fail2ban_logtarget``.
    logtarget: str = "/var/log/fail2ban.log"
    #: ``fail2ban_ignoreself``: the role's *string* ``"true"``/``"false"``,
    #: written verbatim into ``jail.local`` -- a bool would render ``True``.
    ignoreself: Literal["false", "true"] = "true"
    #: ``fail2ban_ignoreips``: joined with spaces into one ``ignoreip`` value,
    #: as the role's ``| join(' ')`` does (D7).
    ignoreip: tuple[str, ...] = ("127.0.0.1/8", "::1")
    #: ``fail2ban_bantime``, in seconds: the assert's ``>= -1 and != 0``.
    bantime: int = 600
    #: ``fail2ban_findtime``, in seconds: the assert's ``> 0``.
    findtime: int = 600
    #: ``fail2ban_maxretry``: the assert's ``> 0``.
    maxretry: int = 5
    #: ``fail2ban_destemail``.
    destemail: str = "root@localhost"
    #: ``fail2ban_sender``. The role's default is
    #: ``root@{{ ansible_facts['fqdn'] }}`` -- ``None`` here runs the
    #: :class:`~reemote.modules.server.HostFqdn` barrier and builds it (D2);
    #: a set value writes straight through and costs no wave.
    sender: str | None = None
    #: ``fail2ban_configuration``: extra items for ``fail2ban.local``, after
    #: the two base ``[Definition]`` options (D3).
    configuration: tuple[IniSetting, ...] = ()
    #: ``fail2ban_jail_configuration``: extra items for ``jail.local``, after
    #: the seven base ``[DEFAULT]`` options.
    jail_configuration: tuple[IniSetting, ...] = ()
    #: ``fail2ban_action_configurations``: items for
    #: ``/etc/fail2ban/action.d/<action>.local``, one file per action.
    action_configurations: tuple[ActionSetting, ...] = ()
    #: ``fail2ban_packages``: ``None`` falls back to the family's frozen
    #: table (:data:`UBUNTU_PACKAGES` or :data:`REDHAT_PACKAGES`).
    packages: tuple[str, ...] | None = None
    #: ``fail2ban_filterd_path``: carried so an existing inventory binds,
    #: and does nothing -- the copy branch is scoped out (D9).
    filterd_path: str | None = None

    @field_validator("bantime")
    @classmethod
    def _bantime_valid(cls, value: int) -> int:
        """``fail2ban_bantime >= -1 and fail2ban_bantime != 0`` (D8)."""
        if value < -1 or value == 0:
            raise ValueError("bantime must be at least -1 and never 0")
        return value

    @field_validator("findtime", "maxretry")
    @classmethod
    def _positive(cls, value: int) -> int:
        """``fail2ban_findtime > 0`` and ``fail2ban_maxretry > 0`` (D8)."""
        if value <= 0:
            raise ValueError("findtime and maxretry must be greater than 0")
        return value


# --- pure helpers ------------------------------------------------------------


@dataclass(frozen=True)
class IniWrite:
    """One ``ini_file`` loop item resolved to its destination file."""

    path: str
    section: str
    option: str
    value: str


@dataclass(frozen=True)
class Fail2banPlan:
    """One host's resolved configure targets, built by :func:`configure_plan`.

    ``settings`` carries every ``ini_option`` request in the role's own order
    (``fail2ban.local`` base-then-user, ``jail.local`` base-then-user, then
    the actions), with every Jinja rendering already done -- the ints are
    strings, ``ignoreip`` is joined, the sender is the barrier's answer.
    ``paths`` is the first-seen order of those files, the list the paired
    mode convergences walk.
    """

    settings: tuple[IniWrite, ...]
    paths: tuple[str, ...]


def ini_name(w: IniWrite) -> str:
    """The stable request name of one ini write (the notification channel)."""
    return f"Configure {w.path} [{w.section}] {w.option}"


def mode_name(path: str) -> str:
    """The stable request name of one paired mode convergence (D4)."""
    return f"Set {path} mode"


def configure_plan(v: Fail2banVars, sender: str) -> Fail2banPlan:
    """``vars/main.yml``'s two base lists plus the user lists, as one stream.

    Pure function of the resolved variables and the (already read) sender
    string: the ``fail2ban_base_configuration``/``base_jail_configuration``
    Jinja templates render to plain ``str`` here -- ints via ``str()``,
    ``ignoreip`` via ``" ".join`` (D7) -- and each user item appends after its
    base list, keeping the role's ``base + user`` loop order and its
    last-write-wins behaviour for a repeated option (D3).
    """
    settings = [
        IniWrite(FAIL2BAN_LOCAL, "Definition", "loglevel", v.loglevel),
        IniWrite(FAIL2BAN_LOCAL, "Definition", "logtarget", v.logtarget),
    ]
    settings += [
        IniWrite(FAIL2BAN_LOCAL, item.section, item.option, item.value)
        for item in v.configuration
    ]
    settings += [
        IniWrite(JAIL_LOCAL, "DEFAULT", "ignoreself", v.ignoreself),
        IniWrite(JAIL_LOCAL, "DEFAULT", "ignoreip", " ".join(v.ignoreip)),
        IniWrite(JAIL_LOCAL, "DEFAULT", "bantime", str(v.bantime)),
        IniWrite(JAIL_LOCAL, "DEFAULT", "findtime", str(v.findtime)),
        IniWrite(JAIL_LOCAL, "DEFAULT", "maxretry", str(v.maxretry)),
        IniWrite(JAIL_LOCAL, "DEFAULT", "destemail", v.destemail),
        IniWrite(JAIL_LOCAL, "DEFAULT", "sender", sender),
    ]
    settings += [
        IniWrite(JAIL_LOCAL, item.section, item.option, item.value)
        for item in v.jail_configuration
    ]
    settings += [
        IniWrite(f"{ACTION_DIR}/{item.action}.local", item.section, item.option, item.value)
        for item in v.action_configurations
    ]
    paths: list[str] = []
    for write in settings:
        if write.path not in paths:
            paths.append(write.path)
    return Fail2banPlan(settings=tuple(settings), paths=tuple(paths))


def notifying_names(plan: Fail2banPlan) -> tuple[str, ...]:
    """Every configure request name that queues ``Restart fail2ban``.

    The three ``ini_file`` tasks all notify, so every ini write and its
    paired mode convergence is in the set (D4); the package install, the
    auth-log ``file`` task and the final service task carry no ``notify`` in
    the role, so their names are deliberately absent.
    """
    return tuple(
        [ini_name(w) for w in plan.settings] + [mode_name(p) for p in plan.paths]
    )


# --- helper deploys ----------------------------------------------------------


def install(v: Fail2banVars, family: str = "Ubuntu") -> Deploy:
    """``Install fail2ban``: the family's package request.

    The role's plain ``ansible.builtin.package`` task is ``apt.packages`` on
    Debian and ``dnf.packages`` on RedHat (``package`` being Ansible's
    cross-family alias). Neither refreshes the cache -- the role has no
    ``update_cache``/metadata task, so neither does this. The RedHat default
    carries ``fail2ban-firewalld`` because EL10 has no ``iptables`` binary for
    the stock banaction (D10). The task notifies nothing.
    """
    packages = v.packages or (REDHAT_PACKAGES if family == "RedHat" else UBUNTU_PACKAGES)
    module = dnf if family == "RedHat" else apt

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            module.packages,
            name="Install fail2ban",
            packages=packages,
            sudo=True,
        )

    return deploy


def configure(plan: Fail2banPlan) -> Deploy:
    """The three ``ini_file`` loops, the auth-log pair, and the service task.

    One request stream, in the role's task order, every request elevated
    (``/etc/fail2ban`` is root-owned). Each file's ini writes are followed by
    its paired :func:`~reemote.modules.files.file` mode convergence (D4); the
    auth-log request is the ``stat`` + conditional ``touch`` collapsed into
    the one fact-gated operation (D5); the final service task is started and
    enabled, never restarted (that is the handler's verb), and notifies
    nothing.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        current: str | None = None
        for write in plan.settings:
            if current is not None and write.path != current:
                yield op(
                    files.file,
                    name=mode_name(current),
                    path=current,
                    mode=CONFIG_MODE,
                    sudo=True,
                )
            yield op(
                files.ini_option,
                name=ini_name(write),
                path=write.path,
                section=write.section,
                option=write.option,
                value=write.value,
                mode=CONFIG_MODE,
                sudo=True,
            )
            current = write.path
        if current is not None:
            yield op(
                files.file,
                name=mode_name(current),
                path=current,
                mode=CONFIG_MODE,
                sudo=True,
            )
        yield op(
            files.file,
            name="Ensure auth log file",
            path=AUTH_LOG,
            mode=CONFIG_MODE,
            sudo=True,
        )
        yield op(
            systemd.service,
            name="Ensure fail2ban is started and enabled",
            service=SERVICE,
            running=True,
            enabled=True,
            sudo=True,
        )

    return deploy


def handler(notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``Restart fail2ban`` with the default state.

    ``service_handler``'s ``restarted`` verb, because the handler task is
    ``service: state=restarted``; it always reports changed, faithful to
    Ansible's service module. An empty ``notified`` set yields no request,
    the converged no-op. ``notified`` is read from the wave the checkpoint
    closed, so it may name machines this body does not act on --
    :func:`~reemote.handlers.service_handler` branches on ``host.name``
    itself, which keeps the wave a host's own.
    """
    return service_handler(notified, (SERVICE,), action="restarted")


# --- the role ----------------------------------------------------------------


def fail2ban(v: VarsSet[Fail2banVars]) -> Deploy:
    """Install and configure fail2ban on Ubuntu and RedHat hosts, and run its handler.

    Args:
        v: The role's resolved variables, one :class:`Fail2banVars` per host
            (``resolve_vars(Fail2banVars, "fail2ban", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. The role publishes no
        outputs: nothing composes it, so the family guard's early return is
        the plain ``return`` of :func:`~reemote.roles.repo_epel.repo_epel`.
        A variable outside the role's model -- the assert playbook's job --
        raises while ``resolve_vars`` runs, before any host is contacted (D8),
        and the body itself raises nothing.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return
        family = host.family

        sender = hv.sender
        if sender is None:
            # The role's default sender is built from ansible_facts['fqdn'];
            # the barrier closes its own wave, and it sits ahead of every
            # request so nothing separates configure from its checkpoint (D2).
            fqdn = yield fact(HostFqdn)
            sender = f"root@{fqdn}" if fqdn else "root@localhost"

        # One request stream: install, then configure. No barrier sits between
        # a notifying request and the checkpoint below -- the driver applies
        # each request before pulling the next, so the ordering is the role's
        # task order.
        yield from install(hv, family)(host)
        plan = configure_plan(hv, sender)
        yield from configure(plan)(host)

        # The checkpoint *is* the notify: it closes the configure wave and
        # names the hosts whose notifying requests changed (D6).
        wave_report = yield checkpoint("configure done")
        notified = changed_hosts(wave_report, notifying_names(plan))
        yield from handler(notified)(host)

    return deploy


__all__ = [
    "ActionSetting",
    "Fail2banVars",
    "IniSetting",
    "fail2ban",
]
