# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The NUT client role (migrated from ``geerlingguy.nut_client``).
#
# Installs and configures the Network UPS Tools client on Ubuntu and RHEL-family
# hosts: the one ``nut-client`` package, the ``MONITOR`` line in the family's
# ``upsmon.conf`` and the ``MODE=netclient`` line in its ``nut.conf`` -- each
# written by the ``lineinfile`` task that also asserts a ``0640`` mode -- the
# unit's running/enabled state, and the role's single ``restart nut-client``
# handler. :func:`nut_client` is the whole task list -- ``tasks/main.yml`` plus
# ``handlers/main.yml`` -- and the role's variables are :class:`NutClientVars`,
# bound from the inventory entry's ``nut_client`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family -- the two the role
# actually configures. ``meta/main.yml`` declares Ubuntu, Debian and Fedora, the
# two ``vars/`` files are ``Debian.yml`` and ``RedHat.yml``, and the CI matrix is
# ``ubuntu2404``/``debian12``/``rockylinux10``/``fedora43``. reemote's ``family``
# vocabulary has no ``Debian`` value, so the Debian branch of upstream's support
# -- ``/etc/nut``, the ``nut-client`` unit -- is the ``"Ubuntu"`` family here, and
# Fedora's is ``"RedHat"`` -- ``/etc/ups``, the ``nut-monitor`` unit (D1). There
# is no Alpine: no ``vars/Alpine.yml``, no Alpine image in the matrix, no apk
# reference anywhere in the role. A host outside both families returns before its
# first ``yield`` -- no requests, no barriers, no log lines.
#
# The stream carries two waves on a fresh host and one on a converged one
# (design doc section 5.7), and the shape is identical on both families:
#
# 0. :func:`install` + :func:`configure` + :func:`service` -- every request the
#    play held, in the play's order, closed by
#    ``checkpoint("configure done")``. The role has no ``register``/``when`` pair
#    and reads nothing between its tasks, so this role has no ``fact`` and no
#    ``act`` barrier at all: the checkpoint is its only barrier.
# 1. :func:`handler` -- ``Restart nut-client (handler)`` on Ubuntu,
#    ``Restart nut-monitor (handler)`` on RedHat, only on the hosts the
#    notification selected. A converged host notifies nobody, the wave holds no
#    records, and the driver never appends it -- which is why the rerun is one
#    wave.
#
# A ``dry`` preview stops at wave 0's checkpoint, so it shows the six requests and
# parks on ``barrier: configure done -> unknown until run``.
#
# :func:`nut_client` returns ``None``: no composing role in the corpus consumes an
# output, so there is no outputs dataclass (§17.2).
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the host-family guard is the body's opening ``if``, not a ``when=`` on
#   every request; upstream's ``Debian`` platform is answered by reemote's
#   ``"Ubuntu"`` family, and Alpine -- which upstream never supported -- is
#   dropped by that guard.
# * D2: ``include_vars: "{{ ansible_os_family }}.yml"`` becomes the frozen
#   :data:`FAMILIES` table -- the config directory and the unit name the two
#   ``vars/`` files carry -- keyed by the inventory ``family``. ``host.family`` is
#   inventory data, so no ``LinuxDistribution`` fact barrier is needed; the gather
#   the play performed only existed to pick a table entry.
# * D3: the generic ``ansible.builtin.package`` task becomes one request on the
#   family's own manager, ``apt.packages`` on Ubuntu and ``dnf.packages`` on
#   RedHat, for the same ``nut-client`` name. On the EL side that name comes from
#   EPEL, and the role never installs the release package and never writes
#   ``enablerepo`` -- so neither does this port; a site that needs it composes the
#   shipped :mod:`~reemote.roles.repo_epel` role first. Neither family gets a
#   cache refresh: the only one in the repository lives in
#   ``molecule/default/converge.yml``, which is test scaffolding.
# * D4: each ``lineinfile`` task becomes a
#   :func:`~reemote.modules.files.transform` request carrying a pure fixpoint --
#   replace the LAST line matching the task's own ``regexp``, append when nothing
#   matches -- plus a paired :func:`~reemote.modules.files.file` request for the
#   ``mode: 0640`` that task asserted: ``transform`` is content-idempotent (it
#   issues no install when the text already matches), while Ansible's
#   ``check_file_attrs`` counted a mode-only drift as ``changed`` and queued the
#   handler. Only the ``upsmon.conf`` pair notifies; the ``nut.conf`` task has no
#   ``notify`` upstream, so its companion converges the mode in silence (D9).
# * D5: ``lineinfile`` defaults to ``create: no`` -- a missing ``upsmon.conf`` made
#   the task an error or a no-op -- whereas ``transform(None)`` creates the file
#   with its one line. The install precedes both edits exactly as it does in the
#   play, so the packaged files are there; on a host where they somehow are not,
#   this role writes what the play would have written to an empty file instead of
#   skipping the configuration.
# * D6: ``ansible.builtin.service`` becomes
#   :func:`~reemote.modules.systemd.service`, whose ``running``/``enabled`` pair is
#   the fact-gated form of the task; both target families ship systemd and reemote
#   models no SysV fallback. ``state: restarted``/``reloaded`` map to the
#   operation's ``restarted``/``reloaded`` verbs, which -- like Ansible's service
#   module -- are stateless and always report changed. The Debian/Ubuntu name is
#   kept verbatim even though Ubuntu 24.04's package installs no
#   ``nut-client.service`` fragment: the name is an ``Alias=`` of
#   ``nut-monitor.service``, which the postinst also enables, so the verbs reach
#   the real unit exactly as upstream's task did.
# * D11: ``reset_failed=True`` (except when ``state=stopped``).  The Debian
#   ``nut-client`` postinst starts ``nut-monitor.service`` automatically, before
#   the role has written its ``upsmon.conf``; ``upsmon`` exits immediately with
#   "insufficient power configured!" and systemd's restart budget is exhausted
#   within seconds.  By the time the role's ``systemd.service`` request fires,
#   ``systemctl start`` is refused with "Start request repeated too quickly".
#   Passing ``reset_failed=True`` causes the operation to emit
#   ``systemctl reset-failed <unit>`` before the start whenever the unit is
#   already in the failed state, clearing the rate-limit counter so the start
#   succeeds with the now-correct configuration.  A ``state=stopped`` host does
#   not want a start, so the reset is skipped in that case.
# * D7: the MONITOR line's three power-management fields stay exactly as the task
#   built them -- the ``1`` power budget is a frozen constant, since the role
#   hardcodes it -- but the model validates that no ``MONITOR`` token is empty or
#   whitespace-bearing, because the line ``upsmon`` parses is six whitespace-
#   separated fields and the play interpolated anything. The management option is
#   a ``Literal`` of the three values NUT accepts, which is what the task's
#   ``| default('secondary')`` was reaching for.
# * D8: the credential stays a role variable. ``password`` rides the transform's
#   line -- so it appears in the spooled file, never in a request name, a log
#   entry or ``report.tree()`` -- and the model's default is upstream's
#   ``password_here`` placeholder. A site sets its real secret in its own inventory
#   mapping; nothing here reads it from the host or from an external store.
# * D9: the handler's ``notify`` flush is an in-stream checkpoint. The
#   ``upsmon.conf`` transform and its mode companion are :func:`notifying_names`;
#   the install, the ``nut.conf`` pair and the service task carry no ``notify``
#   upstream, so their names stay out of the set. The handler has no ``when:`` of
#   its own beyond Ansible's ``not ansible_check_mode``, which has no analogue
#   here (D10).
# * D10: ``when: not ansible_check_mode`` is dropped. reemote has no check mode;
#   the ``dry`` preview plans the requests without contacting a host and stops at
#   the checkpoint, which is the stronger guarantee -- a previewed run cannot have
#   restarted anything because nothing ran.
# """

import re
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint

# --- role constants (defaults/main.yml, vars/*.yml, both target families) -----

#: The one package the role installs, on both families (D3). ``nut-client`` is
#: Debian's and Ubuntu's package name and EPEL's split too, so the task needs no
#: per-family name -- unlike the unit, which does (see :data:`FAMILIES`).
PACKAGE = "nut-client"

#: The ``1`` in ``MONITOR <ups> 1 <user> <pass> <type>``: the power budget the
#: task hardcodes, with no variable of its own (D7).
POWER_BUDGET = "1"

#: ``nut_client_ups`` / ``nut_client_server`` / ``nut_client_username`` /
#: ``nut_client_password`` / ``nut_client_type``.
DEFAULT_UPS = "nut-server"
DEFAULT_SERVER = "127.0.0.1"
DEFAULT_USERNAME = "observer"
DEFAULT_PASSWORD = "password_here"
DEFAULT_TYPE = "secondary"

#: The two ``regexp``s, verbatim: ``"^MONITOR.*"`` and ``'^MODE.+'``. Note the
#: difference -- ``.*`` matches an empty tail, ``.+`` does not.
MONITOR_REGEXP = "^MONITOR.*"
MODE_REGEXP = "^MODE.+"

#: The ``mode: "0640"`` both ``lineinfile`` tasks assert on their file (D4).
CONFIG_MODE = "0640"

#: The two managed file names. Both live in the family's config directory, which
#: is the part that differs between ``vars/Debian.yml`` and ``vars/RedHat.yml``.
UPSMON_BASENAME = "upsmon.conf"
NUT_BASENAME = "nut.conf"

#: ``nut.conf``'s single directive and its value -- the line that turns the
#: packaged daemon from a server-side monitor into a client.
MODE_LINE = "MODE=netclient"

#: The install task's name; it never notifies, so it stays out of
#: :func:`notifying_names` (D9).
INSTALL_NAME = "Ensure NUT Client is installed."

#: The ``upsmon.conf`` edit and its mode companion -- the role's only notifying
#: pair (D9).
UPSMON_NAME = "Change UPSMON configuration."
UPSMON_MODE_NAME = "Ensure upsmon.conf mode."

#: The ``nut.conf`` edit and its mode companion; silent, as upstream's task was.
NUT_NAME = "Change NUT configuration."
NUT_MODE_NAME = "Ensure nut.conf mode."

#: The service task's name; no ``notify`` upstream, so not notifying.
SERVICE_NAME = "Ensure NUT Client is running (if configured)."

#: The single notification read: the checkpoint that closes the play's task list,
#: whose report answers the handler's ``notify``.
CONFIG_CHECKPOINT = "configure done"


class NutClientVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``nut_client`` role mapping, so ``ups`` there sets
    :attr:`ups`. The four MONITOR fields feed one line, and that line is six
    whitespace-separated fields (``MONITOR <ups>@<host> <budget> <user> <pass>
    <type>``) which ``upsmon`` re-parses, so a token that is empty or carries
    whitespace is rejected here rather than written out as a corrupted line (D7).
    A password is deliberately not validated for content -- it is opaque -- only
    for being one token (D8).

    Sequences are ``tuple``, never ``list``: the model is frozen and hashable, and
    a value that reaches :func:`~reemote.core.op` must hash (design doc section
    8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``nut_client_ups``: the UPS name the exporter publishes, left of the ``@``.
    ups: str = DEFAULT_UPS
    #: ``nut_client_server``: the host of the ``nut-server`` to monitor.
    server: str = DEFAULT_SERVER
    #: ``nut_client_username``: the ``upsd`` account named in ``upsd.users``.
    username: str = DEFAULT_USERNAME
    #: ``nut_client_password``: that account's password (D8).
    password: str = DEFAULT_PASSWORD
    #: ``nut_client_type``: the management option, one of the three ``upsmon``
    #: accepts. ``secondary`` is the role's default and the homelab answer (D7).
    type: Literal["primary", "secondary", "standalone"] = DEFAULT_TYPE
    #: ``nut_client_state``: the service verb. ``started``/``stopped`` are the
    #: fact-gated pair, ``restarted``/``reloaded`` the stateless ones.
    state: Literal["started", "stopped", "restarted", "reloaded"] = "started"
    #: ``nut_client_enabled``: whether the unit is enabled at boot.
    enabled: bool = True

    @field_validator("ups", "server", "username", "password")
    @classmethod
    def _monitor_token(cls, value: str) -> str:
        """Reject a MONITOR field that is empty or not a single token (D7)."""
        fields = value.split()
        if not fields:
            raise ValueError("the MONITOR line needs a non-empty value here")
        if len(fields) > 1 or fields[0] != value:
            raise ValueError(
                f"the MONITOR line is whitespace-separated, so {value!r} "
                "cannot be one of its fields"
            )
        return value


@dataclass(frozen=True)
class FamilyProfile:
    """One family's ``vars/<Family>.yml``: its manager, directory and unit.

    The role's per-family surface is exactly these three values. The package
    name, the two file names, the mode and both ``regexp``s are the same
    everywhere, so nothing else is keyed by family (D2, D3).
    """

    installer: Callable[..., Any]
    config_path: str
    service: str


#: The two supported families; anything else (Alpine) never reaches a request
#: (D1). ``Debian.yml``'s pair answers for the ``"Ubuntu"`` family because
#: reemote's family vocabulary has no ``Debian`` value (D1).
FAMILIES: dict[str, FamilyProfile] = {
    "Ubuntu": FamilyProfile(
        installer=apt.packages,
        config_path="/etc/nut",
        service="nut-client",
    ),
    "RedHat": FamilyProfile(
        installer=dnf.packages,
        config_path="/etc/ups",
        service="nut-monitor",
    ),
}


@dataclass(frozen=True)
class ConfigEdit:
    """One resolved ``lineinfile`` task: its two request names, its target, its
    stable pure transform, and whether changing it notifies (D9)."""

    name: str
    mode_name: str
    path: str
    transform: Callable[[str | None], str]
    notifying: bool


@dataclass(frozen=True)
class NutClientPlan:
    """One host's resolved targets, built by :func:`configure_plan`.

    Every value the stream needs -- the manager, the config directory, the unit,
    the two file edits with their frozen transforms, and the unit's wanted state
    -- is decided before the first request, so every stage is a pure function of
    this one frozen object.
    """

    installer: Callable[..., Any]
    config_path: str
    daemon: str
    state: str
    enabled: bool
    edits: tuple[ConfigEdit, ...]


# --- pure helpers ------------------------------------------------------------


def lineinfile_transform(regexp: str, line: str) -> Callable[[str | None], str]:
    """Ansible ``lineinfile {regexp, line, state: present}`` as a pure transform.

    The contract of ``lineinfile``'s ``present`` branch with a ``regexp`` and no
    ``first_match_only``: the module scans every line and keeps the *last* match,
    so exactly that one line is replaced and earlier matches stay. When nothing
    matches, the line is appended. A matched line already equal to ``line`` writes
    nothing (and never reflows the file), which is the module's own exact-line
    idempotence, and the result is a fixpoint:
    ``transform(transform(x)) == transform(x)``.

    ``None`` -- the file absent -- produces the file with the line in it (D5).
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


def monitor_line(hv: NutClientVars) -> str:
    """``tasks/main.yml``'s interpolated ``line:``, field for field (D7).

    ``MONITOR {{ nut_client_ups }}@{{ nut_client_server }} 1
    {{ nut_client_username }} {{ nut_client_password }} {{ nut_client_type }}``
    -- with the power budget and the separator spelling upstream used.
    """
    return (
        f"MONITOR {hv.ups}@{hv.server} {POWER_BUDGET} "
        f"{hv.username} {hv.password} {hv.type}"
    )


def edit_paths(config_path: str) -> tuple[str, str]:
    """The family's ``upsmon.conf`` and ``nut.conf``, in the task's order."""
    return f"{config_path}/{UPSMON_BASENAME}", f"{config_path}/{NUT_BASENAME}"


def configure_plan(hv: NutClientVars, family: str) -> NutClientPlan:
    """Freeze every read the stream needs, answered from the family's table.

    The two ``lineinfile`` tasks become stable pure transforms built once per host
    here, so the callables the requests carry survive the wave's hashing. The task
    order is upstream's -- ``upsmon.conf`` before ``nut.conf`` -- so the tree
    order is too, and only the first pair carries the notification (D9).
    """
    profile = FAMILIES[family]
    upsmon_path, nut_path = edit_paths(profile.config_path)
    return NutClientPlan(
        installer=profile.installer,
        config_path=profile.config_path,
        daemon=profile.service,
        state=hv.state,
        enabled=hv.enabled,
        edits=(
            ConfigEdit(
                name=UPSMON_NAME,
                mode_name=UPSMON_MODE_NAME,
                path=upsmon_path,
                transform=lineinfile_transform(MONITOR_REGEXP, monitor_line(hv)),
                notifying=True,
            ),
            ConfigEdit(
                name=NUT_NAME,
                mode_name=NUT_MODE_NAME,
                path=nut_path,
                transform=lineinfile_transform(MODE_REGEXP, MODE_LINE),
                notifying=False,
            ),
        ),
    )


def notifying_names(plan: NutClientPlan) -> tuple[str, ...]:
    """Every request name that queues ``restart nut-client``.

    Enumerated from the same frozen plan the deploy was built from, so the
    notification set matches the requests exactly: the ``upsmon.conf`` edit and
    its mode companion (D4). The install, the ``nut.conf`` pair and the service
    task have no ``notify`` upstream, so their names are deliberately absent (D9).
    """
    names = [edit.name for edit in plan.edits if edit.notifying]
    names.extend(edit.mode_name for edit in plan.edits if edit.notifying)
    return tuple(names)


# --- helper deploys ----------------------------------------------------------


def install(plan: NutClientPlan) -> Deploy:
    """``tasks/main.yml`` task 2: the package, on the family's manager (D3).

    Both managers are fact-gated on their installed-packages read, so the request
    reports ``changed`` only when NUT really installs -- which is what keeps a
    converged rerun's tree free of a spurious install line, and why the silent
    name never notifies anyway.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            plan.installer,
            name=INSTALL_NAME,
            packages=(PACKAGE,),
            sudo=True,
        )

    return deploy


def configure(plan: NutClientPlan) -> Deploy:
    """``tasks/main.yml`` tasks 3 and 4: the two ``lineinfile`` edits and modes.

    One :func:`~reemote.modules.files.transform` per task, each carrying the
    fixpoint built for its own ``regexp``/``line`` pair, and each followed by the
    :func:`~reemote.modules.files.file` companion that converges the ``0640`` the
    same task asserted (D4). The pairs keep the play's order, and only the first
    pair notifies.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for edit in plan.edits:
            yield op(
                files.transform,
                name=edit.name,
                path=edit.path,
                transform=edit.transform,
                mode=CONFIG_MODE,
                sudo=True,
            )
            yield op(
                files.file,
                name=edit.mode_name,
                path=edit.path,
                mode=CONFIG_MODE,
                sudo=True,
            )

    return deploy


def service(plan: NutClientPlan) -> Deploy:
    """``tasks/main.yml`` task 5: the unit's running and enabled state (D6, D11).

    The ``state:`` variable selects the verbs the same way the Postfix and ClamAV
    service tasks do; ``enabled`` is the second half of the upstream task. The
    request never notifies -- upstream's service task carries no ``notify``, and
    Ansible flushes handlers at the end of the play anyway, after this task has
    run. Its ``when: not ansible_check_mode`` is dropped (D10).

    ``reset_failed`` is set for every state except ``stopped`` (D11): the Debian
    postinst starts the unit automatically before the role has written its
    ``upsmon.conf``, exhausting systemd's start budget within seconds.  Without
    the reset, the role's own ``systemctl start`` is refused with "Start request
    repeated too quickly" even though the config is now valid.  A ``state=stopped``
    host does not want a start, so the reset is skipped there.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        state = plan.state
        yield op(
            systemd.service,
            name=SERVICE_NAME,
            service=plan.daemon,
            running=state != "stopped",
            restarted=state == "restarted",
            reloaded=state == "reloaded",
            enabled=plan.enabled,
            reset_failed=state != "stopped",
            sudo=True,
        )

    return deploy


def handler(plan: NutClientPlan, notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart nut-client``.

    A ``service``-bodied handler, so the :func:`~reemote.handlers.restart_handler`
    factory applies -- and it takes the *family's* unit name, which is why the
    RedHat restart reads ``Restart nut-monitor (handler)``. An empty ``notified``
    set yields no request: the converged no-op Ansible's un-notified handler gives
    for free. ``restarted`` always reports changed, faithful to Ansible.
    """
    return restart_handler(notified, plan.daemon)


# --- the role ----------------------------------------------------------------


def nut_client(v: VarsSet[NutClientVars]) -> Deploy:
    """Install and configure the NUT client on Ubuntu and RedHat hosts, run handler.

    Args:
        v: The role's resolved variables, one :class:`NutClientVars` per host
            (``resolve_vars(NutClientVars, "nut_client", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns ``None`` for every
        host it runs -- no composing role in the corpus consumes an output
        (§17.2), and the family guard's early return returns it too.

    Raises:
        ValueError: A role variable is invalid -- a ``MONITOR`` field that is
            empty or carries whitespace, a management option outside NUT's three,
            an unknown ``state``, or a typoed role-mapping key. Each is raised by
            :func:`~reemote.rolevars.resolve_vars` while the inventory is
            resolved, before any host is contacted. The deploy body raises nothing
            of its own: the role has no ``act`` barrier whose ``Result`` it would
            have to interpret.
        CommandError: A request of the wave fails on the host -- a refused
            ``apt-get install nut-client``, a ``systemctl`` the unit rejects. The
            driver propagates the typed error (with ``HostConnectionError`` and
            ``PrivilegeError`` for the transport and elevation failures) and
            closes every host in its own ``finally``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in FAMILIES:
            return None
        plan = configure_plan(hv, host.family)

        # Wave 0: the play's four tasks in the play's order. No barrier sits
        # between them because the role reads nothing between them -- no
        # register, no probe, no stat loop.
        yield from install(plan)(host)
        yield from configure(plan)(host)
        yield from service(plan)(host)

        # The handler notification read. The checkpoint must immediately follow
        # the stage it reports on, and the six requests above are that stage.
        report = yield checkpoint(CONFIG_CHECKPOINT)

        # Wave 1 (conditional): the restart, only on the hosts a notifying
        # request changed. On a converged host the set is empty, no request is
        # built and the wave is never appended -- one wave on the rerun (D9).
        notified = changed_hosts(report, notifying_names(plan))
        yield from handler(plan, notified)(host)

        return None

    return deploy


__all__ = [
    "NutClientVars",
    "nut_client",
]
