# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The logrotate role (migrated from ``robertdebock.logrotate``).
#
# Installs the ``logrotate`` package and writes its configuration: the global
# ``/etc/logrotate.conf``, one ``/etc/logrotate.d/<name>`` file per entry (and
# the removal of the entries declared ``absent``), the ``logrotate.timer`` unit
# state, and the ``OnCalendar=hourly`` timer drop-in the role writes when the
# global frequency is ``hourly``. :func:`logrotate` is the whole task list and
# :class:`LogrotateVars` is ``defaults/main.yml``, bound from the inventory
# entry's ``logrotate`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"``, ``"RedHat"`` and ``"Alpine"`` OS families.
# The role's ``vars/main.yml`` dispatch collapses to the frozen tables below:
# the package list, the two config paths and the ``su`` owner are constant, and
# only the managed unit varies -- ``logrotate.timer`` on Ubuntu, nothing on
# RedHat and Alpine, which drive rotation from cron. An off-target host returns
# before its first ``yield`` and emits no requests, no barriers and no log
# lines at all.
#
# The stream is ONE wave. The role ships no ``handlers/main.yml``, no
# ``command:``/``shell:`` probe, no ``stat`` and no ``register:``, so there is
# nothing to read between tasks: no ``checkpoint``, no ``act`` and no ``fact``
# barrier. :func:`install`, :func:`configure` and :func:`timer` are one request
# stream in the role's task order, and ``run_waves`` materializes and applies
# each request before pulling the next, so the package is present before the
# unit it starts and the rendered text is complete before it is installed:
#
#     yield from install(host.family)(host)   # "Install logrotate"
#     yield from configure(plan)(host)        # the conf, then the entries, then the removals
#     yield from timer(plan)(host)            # the unit state, then the hourly drop-in
#
# :func:`logrotate` publishes no outputs -- nothing composes it today -- so the
# family guard's early return is the plain ``return`` of
# :func:`~reemote.roles.repo_epel.repo_epel`.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1 the family guard is the body's opening ``if``, not a ``when:`` on every
#   request, and ``vars/main.yml``'s three lookups freeze into constants. Two of
#   those lookups are keyed on things reemote does not gather: the ``su`` owner
#   pair on ``ansible_facts['distribution']`` (only ``Debian`` differs, so all
#   three targets resolve ``root root`` -- Debian proper is out of scope, and
#   ``user``/``group`` stay overridable) and the unit on
#   ``ansible_facts['os_family']`` plus ``distribution_major_version`` (every EL
#   and Alpine entry is ``""``, so no version read is needed).
# * D2 ``tasks/assert.yml``'s 24 gates become pydantic validation: the two
#   frequency sets and ``service_state`` are :data:`~typing.Literal` fields, the
#   ``path``/``paths`` exclusivity and the ``create_*`` all-or-nothing rule are
#   model validators, and a bad value raises ``ValidationError`` (a
#   ``ValueError``) while the inventory resolves -- before any host is
#   contacted, not after the install. Where an empty string would render a
#   broken directive the gate is tightened from "is string and is not none" to
#   non-empty.
# * D3 the two ``template:`` tasks render control-side from the role's own
#   bundled templates and install through ``files.install``, rather than through
#   :func:`~reemote.modules.logrotate.rule`: that operation types fifteen of the
#   twenty-four keys ``entry.j2`` reads (it has no spelling for
#   ``copylog``/``copy``, ``copytruncate``, ``maxsize``, ``minsize``, ``su``,
#   ``dateext``, ``dateformat``, ``dateyesterday`` or ``nomissingok``) and would
#   silently drop the other nine (issue #138). The templates are vendored
#   verbatim, so every key renders and an unset key stays *undefined* -- each
#   optional field defaults to ``None`` and is dumped with ``exclude_none=True``,
#   which is what keeps ``{% if item.compress is defined %}`` meaningful.
# * D4 the role's two ``loop: logrotate_entries`` tasks stay two passes: every
#   ``present`` entry is written first, then every ``absent`` one removed, in
#   the role's own task order and in list order within each.
# * D5 ``template:``/``file: state=absent`` map to ``files.install`` and
#   ``files.file(present=False)``. ``files.install`` is content-idempotent: the
#   ``mode: "0644"`` rides every write but is never compared, so a ``chmod``
#   drift on a managed file does not re-install (``files.file`` owns metadata).
# * D6 ``community.general.ini_file`` becomes :func:`~reemote.modules.systemd.dropin`,
#   which owns the whole ``override.conf`` fragment instead of merging one
#   option into it, and chains a ``daemon-reload`` after the write or the
#   removal that the Ansible task never ran -- without it systemd keeps the
#   old ``OnCalendar`` until something else reloads.
# * D7 ``logrotate_packages``, ``logrotate_config_directory``,
#   ``logrotate_config_file`` and ``logrotate_confd_directory`` live in
#   ``vars/main.yml``, not ``defaults/main.yml``, so they are module constants
#   rather than variables.
# * D8 ``ansible_managed`` is frozen to its default ``# Ansible managed``: a
#   timestamped header would rewrite both configs on every run, breaking
#   idempotence.
# * D9 the templates' stale static comments ("# rotate log files weekly" above
#   a ``daily`` line, "# keep 4 weeks worth of backlogs" above ``rotate 7``) are
#   kept verbatim, because the vendored template is what makes the rendered file
#   byte-identical to Ansible's.
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ..core import op
from ..hosts import Host
from ..modules import apk, apt, dnf, files, systemd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem

# --- role constants (defaults/main.yml + vars/main.yml, three target families) ---

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: ``logrotate_packages``, from ``vars/main.yml`` (D7). The role installs
#: nothing else -- ``robertdebock.cron`` is a *prepare* role, not a dependency.
PACKAGES = ("logrotate",)

#: ``logrotate_config_directory``/``logrotate_config_file`` and
#: ``logrotate_confd_directory``, all three from ``vars/main.yml`` (D7).
CONFIG_PATH = "/etc/logrotate.conf"
CONFD_DIR = "/etc/logrotate.d"

#: The ``mode: "0644"`` both ``template:`` tasks set.
CONFIG_MODE = "0644"

#: ``_logrotate_user``/``_logrotate_group``, resolved for the three targets:
#: both tables are keyed on ``ansible_facts['distribution']``, whose only
#: non-default entry is ``Debian: adm`` (D1). Overridable variables, as in the
#: role's ``defaults/main.yml``.
DEFAULT_USER = "root"
DEFAULT_GROUP = "root"

#: ``_logrotate_service`` → ``logrotate_service``. The table is keyed on
#: ``os_family``: Ubuntu falls through to the ``default`` entry, while every
#: RedHat and Alpine entry is ``""`` because those families rotate from cron.
#: An empty unit name is the role's own ``when: logrotate_service != ""`` gate,
#: and it also suppresses the hourly drop-in (D5).
UBUNTU_SERVICE = "logrotate.timer"
SERVICE_BY_FAMILY: dict[str, str] = {
    "Ubuntu": UBUNTU_SERVICE,
    "RedHat": "",
    "Alpine": "",
}

#: The ``Enable hourly logrotate`` task's fragment: ``section=Timer``,
#: ``option=OnCalendar``, ``value=hourly``, as ``systemd.dropin`` owns the whole
#: file (D6). The drop-in name is the task's ``override``.
HOURLY_DROPIN_NAME = "override"
HOURLY_DROPIN_CONTENT = "[Timer]\nOnCalendar=hourly\n"

#: The four values ``assert.yml`` accepts for a frequency, global or per entry.
FREQUENCY = Literal["hourly", "daily", "weekly", "monthly"]

#: ``templates/logrotate.conf.j2``, verbatim but for the frozen managed header
#: (D8, D9). Rendered control-side by :func:`render_conf` with Ansible's
#: whitespace defaults, which is what
#: :func:`reemote.roles._render.jinja2_environment` reproduces.
LOGROTATE_CONF_TEMPLATE = """# Ansible managed

# see "man logrotate" for details
# rotate log files weekly
{{ logrotate_frequency }}

# use the syslog group by default, since this is the owning group
# of /var/log/syslog.
su {{ logrotate_user }} {{ logrotate_group }}

# keep 4 weeks worth of backlogs
rotate {{ logrotate_keep }}

# create new (empty) log files after rotating old ones
{% if logrotate_create %}
create
{% else %}
#create
{% endif %}

{% if logrotate_dateext %}
dateext
{% else %}
#dateext
{% endif %}

{% if logrotate_compress %}
compress
{% else %}
#compress
{% endif %}

# packages drop log rotation information into this directory
include /etc/logrotate.d

# system-specific logs may be configured here
"""

#: ``templates/entry.j2``, verbatim but for the frozen managed header, and with
#: every ``item.`` key the role documents (:attr:`LogrotateVars.entries`).
#: An undefined key is an *unset* field, which is why the model's optionals
#: default to ``None`` and are dumped with ``exclude_none=True`` (D3).
ENTRY_TEMPLATE = """# Ansible managed

{% if item.paths is defined %}{{ item.paths | join(' ') }} {% else %}{{ item.path }} {% endif %}{

{% if item.frequency is defined %}    {{ item.frequency }}
{% endif -%}{% if item.compress is defined and item.compress %}    compress
{% elif item.compress is defined and not item.compress %}    nocompress
{% endif -%}{% if item.delaycompress is defined and item.delaycompress %}    delaycompress
{% endif -%}{% if item.keep is defined %}    rotate {{ item.keep }}
{% endif -%}{% if item.maxsize is defined %}    maxsize {{ item.maxsize }}
{% endif -%}{% if item.minsize is defined %}    minsize {{ item.minsize }}
{% endif -%}{% if item.missingok is defined and item.missingok %}    missingok
{% endif -%}{% if item.nomissingok is defined and item.nomissingok %}    nomissingok
{% endif -%}{% if item.notifempty is defined and item.notifempty %}    notifempty
{% endif -%}{% if item.copylog is defined and item.copylog %}    copy
{% endif -%}{% if item.copytruncate is defined and item.copytruncate %}    copytruncate
{% endif -%}{% if item.create is defined and item.create %}    create{% if item.create_mode is defined %} {{ item.create_mode }}{% endif -%}{% if item.create_user is defined %} {{ item.create_user }}{% endif -%}{% if item.create_group is defined %} {{ item.create_group }}{% endif -%}
{{ '' }}
{% endif -%}{% if item.su is defined and item.su %}    su {{ item.su }}
{% endif -%}{% if item.sharedscripts is defined and item.sharedscripts %}    sharedscripts
{% endif -%}{% if item.dateext is defined and item.dateext %}    dateext
{% endif -%}{% if item.dateformat is defined and item.dateformat %}    dateformat {{ item.dateformat }}
{% endif -%}{% if item.dateyesterday is defined and item.dateyesterday %}    dateyesterday
{% endif -%}{% if item.prerotate is defined %}    prerotate
{%   set _prerotate_cmds = [item.prerotate] if item.prerotate is string else item.prerotate %}
{%   for cmd in _prerotate_cmds %}        {{ cmd }}
{%   endfor %}    endscript
{% endif -%}{% if item.postrotate is defined %}    postrotate
{%   set _postrotate_cmds = [item.postrotate] if item.postrotate is string else item.postrotate %}
{%   for cmd in _postrotate_cmds %}        {{ cmd }}
{%   endfor %}    endscript
{% endif -%}
}
"""


# --- typed role variables ----------------------------------------------------


class LogrotateEntry(BaseModel):
    """One ``logrotate_entries`` item: a ``/etc/logrotate.d`` file.

    Every field but :attr:`name` mirrors an ``item.`` key of ``entry.j2`` and
    defaults to ``None`` so it stays *undefined* for the template -- the role
    renders no directive for a key the playbook never set, and logrotate then
    inherits the global one. Sequences are ``tuple``, never ``list``: the model
    is frozen and hashable, and the entries ride into the plan the body builds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``item.name``: both the drop-in's file name and its request label.
    name: str
    #: ``item.state``: ``absent`` removes the file instead of writing it.
    state: Literal["present", "absent"] = "present"
    #: ``item.path``: the single glob the rule rotates (D2, exclusive with
    #: :attr:`paths`).
    path: str | None = None
    #: ``item.paths``: several paths in one rule header (D2, exclusive with
    #: :attr:`path`).
    paths: tuple[str, ...] | None = None
    #: ``item.frequency``: one of the role's four values, else inherited.
    frequency: FREQUENCY | None = None
    #: ``item.keep``: the ``rotate`` count.
    keep: int | None = None
    #: ``item.compress``: ``true`` writes ``compress``, ``false`` ``nocompress``,
    #: unset writes neither.
    compress: bool | None = None
    #: ``item.delaycompress``.
    delaycompress: bool | None = None
    #: ``item.missingok``.
    missingok: bool | None = None
    #: ``item.nomissingok``.
    nomissingok: bool | None = None
    #: ``item.notifempty``.
    notifempty: bool | None = None
    #: ``item.copylog``: the ``copy`` directive.
    copylog: bool | None = None
    #: ``item.copytruncate``.
    copytruncate: bool | None = None
    #: ``item.create``: emit ``create``, optionally with the three values below.
    create: bool | None = None
    #: ``item.create_mode``.
    create_mode: str | None = None
    #: ``item.create_user``.
    create_user: str | None = None
    #: ``item.create_group``.
    create_group: str | None = None
    #: ``item.maxsize``: a size with its unit text (``"128M"``).
    maxsize: str | None = None
    #: ``item.minsize``.
    minsize: str | None = None
    #: ``item.su``: the owner pair as the role spells it, ``"root root"``.
    su: str | None = None
    #: ``item.sharedscripts``.
    sharedscripts: bool | None = None
    #: ``item.dateext``.
    dateext: bool | None = None
    #: ``item.dateformat`` (``"-%Y%m%d"``).
    dateformat: str | None = None
    #: ``item.dateyesterday``.
    dateyesterday: bool | None = None
    #: ``item.prerotate``: one command or several (D2).
    prerotate: str | tuple[str, ...] | None = None
    #: ``item.postrotate``.
    postrotate: str | tuple[str, ...] | None = None

    @field_validator("name")
    @classmethod
    def _name_is_a_file_name(cls, value: str) -> str:
        """The drop-in's file name: non-empty, and one path segment (D2).

        The role only asserts ``item.name is string``, but the name is also
        concatenated into ``/etc/logrotate.d/<name>``, so a separator would let
        one entry write outside the directory it manages.
        """
        if not value or "/" in value or value in (".", ".."):
            raise ValueError("name must be a single, non-empty file name")
        return value

    @field_validator(
        "create_mode",
        "create_user",
        "create_group",
        "maxsize",
        "minsize",
        "su",
        "dateformat",
    )
    @classmethod
    def _value_non_empty(cls, value: str | None) -> str | None:
        """A set string option is non-empty (D2): an empty ``maxsize`` renders
        a bare directive logrotate rejects."""
        if value is not None and not value:
            raise ValueError("a set option must be a non-empty string")
        return value

    @field_validator("path")
    @classmethod
    def _path_is_absolute(cls, value: str | None) -> str | None:
        """A rule path is absolute: the role's own entries all are (D2)."""
        if value is not None and not value.startswith("/"):
            raise ValueError("path must be an absolute log path or glob")
        return value

    @field_validator("paths")
    @classmethod
    def _paths_are_absolute(
        cls, value: tuple[str, ...] | None
    ) -> tuple[str, ...] | None:
        """Each item of ``item.paths`` is a non-empty absolute path (D2)."""
        if value is not None and any(
            not path or not path.startswith("/") for path in value
        ):
            raise ValueError("each paths entry must be a non-empty absolute path")
        return value

    @field_validator("prerotate", "postrotate")
    @classmethod
    def _script_is_non_empty(
        cls, value: str | tuple[str, ...] | None
    ) -> str | tuple[str, ...] | None:
        """``assert.yml``: a sequence script is non-empty and all strings (D2).

        A single command may be any string -- an empty one renders an empty
        script line, which is what the role writes for
        ``postrotate: ""``, and pydantic has already rejected a non-string.
        """
        if isinstance(value, tuple) and not value:
            raise ValueError("a prerotate/postrotate tuple needs a command")
        return value

    @model_validator(mode="after")
    def _entry_valid(self) -> "LogrotateEntry":
        """The ``assert.yml`` entry gates, on the whole item (D2).

        A managed entry needs exactly one of ``path``/``paths``; an ``absent``
        one needs nothing but its name. When any ``create_*`` key appears all
        three must, which is the assert's own conjunctive gate.
        """
        if self.state == "absent":
            return self
        if (self.path is None) == (self.paths is None):
            raise ValueError(
                f"entry {self.name!r} needs exactly one of path or paths"
            )
        if self.paths is not None and not self.paths:
            raise ValueError(f"entry {self.name!r} has an empty paths list")
        created = (self.create_mode, self.create_user, self.create_group)
        if any(value is not None for value in created) and any(
            value is None for value in created
        ):
            raise ValueError(
                f"entry {self.name!r} needs create_mode, create_user and "
                "create_group together"
            )
        return self


class LogrotateVars(BaseModel):
    """``defaults/main.yml``, with bare field names and the role's own defaults."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``logrotate_frequency``: the assert's closed set, as a Literal (D2). The
    #: ``hourly`` value is what writes the timer drop-in (D6).
    frequency: FREQUENCY = "weekly"
    #: ``logrotate_keep``: the global ``rotate`` count.
    keep: int = 4
    #: ``logrotate_compress``.
    compress: bool = True
    #: ``logrotate_dateext``.
    dateext: bool = False
    #: ``logrotate_create``: the global ``create`` directive.
    create: bool = True
    #: ``logrotate_user``: the global ``su`` owner, from the frozen table (D1).
    user: str = DEFAULT_USER
    #: ``logrotate_group``: the global ``su`` group. ``root`` on all three
    #: targets -- the table's one exception is Debian proper, which is out of
    #: scope (D1).
    group: str = DEFAULT_GROUP
    #: ``logrotate_service_state``. A stopped timer still runs rotation when
    #: systemd starts it on its schedule, so the role's two states stay
    #: distinct here rather than collapsing to ``enabled``.
    service_state: Literal["started", "stopped"] = "started"
    #: ``logrotate_service_enabled``.
    service_enabled: bool = True
    #: ``logrotate_entries``: the ``/etc/logrotate.d`` files. Undefined in
    #: ``defaults/main.yml``, so the role's two loops skip it entirely.
    entries: tuple[LogrotateEntry, ...] = ()

    @field_validator("user", "group")
    @classmethod
    def _owner_non_empty(cls, value: str) -> str:
        """``assert.yml``'s ``is string and is not none``, tightened (D2).

        An empty owner renders ``su  `` -- a directive logrotate fails on -- so
        the global pair must both be spelled.
        """
        if not value:
            raise ValueError("user and group must be non-empty")
        return value

    @model_validator(mode="after")
    def _entries_valid(self) -> "LogrotateVars":
        """Reject a duplicated entry name, which the role cannot express.

        Two items named alike would template to the same destination, so the
        last write wins silently; the name is also the request label, so it has
        to be unique for the report to stay readable.
        """
        names = [entry.name for entry in self.entries]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(
                f"logrotate_entries repeats the name(s): {', '.join(duplicates)}"
            )
        return self


# --- pure helpers ------------------------------------------------------------


@dataclass(frozen=True)
class Dropin:
    """One ``logrotate.d`` file: its entry name and its rendered text."""

    name: str
    content: str


@dataclass(frozen=True)
class LogrotatePlan:
    """One host's resolved targets, built by :func:`logrotate_plan`.

    ``dropins`` carries every entry to write, in list order, with its Jinja
    rendering already done; ``removals`` the names to delete (D4). ``service``
    is the family's unit, empty where the family has none -- which gates both
    the service request and the timer drop-in, exactly as the role's two
    ``when: logrotate_service != ""`` do.
    """

    config_content: str
    dropins: tuple[Dropin, ...]
    removals: tuple[str, ...]
    service: str
    hourly: bool
    running: bool
    enabled: bool


def render(template_text: str, **context: Any) -> str:
    """Render one bundled template with Ansible's Jinja2 environment.

    The jinja2 import lives inside this function (through
    :func:`reemote.roles._render.jinja2_environment`) so that importing
    ``reemote.roles`` stays clean without the ``reemote[templates]`` extra
    (§17.4). The environment reproduces Ansible's whitespace handling
    byte-for-byte, which is the whole point of vendoring the templates (D3).
    """
    from ._render import jinja2_environment

    return jinja2_environment().from_string(template_text).render(**context)


def render_conf(v: LogrotateVars) -> str:
    """``templates/logrotate.conf.j2`` for the global variables."""
    return render(
        LOGROTATE_CONF_TEMPLATE,
        logrotate_frequency=v.frequency,
        logrotate_user=v.user,
        logrotate_group=v.group,
        logrotate_keep=v.keep,
        logrotate_create=v.create,
        logrotate_dateext=v.dateext,
        logrotate_compress=v.compress,
    )


def render_entry(entry: LogrotateEntry) -> str:
    """``templates/entry.j2`` for one drop-in.

    ``exclude_none=True`` is what turns an unset field back into an undefined
    template variable, so a key the operator never set emits no directive and
    the entry inherits the global one (D3).
    """
    return render(ENTRY_TEMPLATE, item=entry.model_dump(exclude_none=True))


def dropin_path(name: str) -> str:
    """The destination of one entry -- ``template: dest`` for the role's loop."""
    return f"{CONFD_DIR}/{name}"


def logrotate_plan(v: LogrotateVars, family: str) -> LogrotatePlan:
    """Freeze one host's targets: the rendered conf, its entries and its unit.

    Pure control-side work -- no read, no barrier -- which is why the whole
    plan can be built before the first request leaves the body. The two entry
    lists are the role's two loops: writes first, then removals (D4).
    """
    return LogrotatePlan(
        config_content=render_conf(v),
        dropins=tuple(
            Dropin(name=entry.name, content=render_entry(entry))
            for entry in v.entries
            if entry.state != "absent"
        ),
        removals=tuple(
            entry.name for entry in v.entries if entry.state == "absent"
        ),
        service=SERVICE_BY_FAMILY[family],
        hourly=v.frequency == "hourly",
        running=v.service_state == "started",
        enabled=v.service_enabled,
    )


# --- helper deploys ----------------------------------------------------------


def install(family: str) -> Deploy:
    """``Install logrotate``: the family's package request.

    The role's plain ``ansible.builtin.package`` task is ``apt.packages`` on
    Ubuntu, ``dnf.packages`` on RedHat and ``apk.packages`` on Alpine
    (``package`` being Ansible's cross-family alias). None refreshes the cache:
    the role has no ``update_cache``/metadata task, so neither does this, and
    ``prepare.yml``'s ``robertdebock.bootstrap`` owns the index (D7).
    """
    if family == "RedHat":
        module = dnf
    elif family == "Alpine":
        module = apk
    else:
        module = apt

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            module.packages,
            name="Install logrotate",
            packages=PACKAGES,
            sudo=True,
        )

    return deploy


def configure(plan: LogrotatePlan) -> Deploy:
    """``Configure logrotate`` and the two ``logrotate_entries`` loops.

    The global conf and every managed drop-in are spool-installs at 0644
    root:root (D5), content-idempotent, so a converged host reports no change
    and rewrites nothing. Removals are :func:`~reemote.modules.files.file`
    ``present=False``, which is also what deletes a file a package installed --
    faithful to the role, which manages the whole ``logrotate.d`` name space.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.install,
            name="Configure logrotate",
            content=plan.config_content,
            dest=CONFIG_PATH,
            mode=CONFIG_MODE,
            user="root",
            group="root",
            sudo=True,
        )
        for dropin in plan.dropins:
            yield op(
                files.install,
                name=f"Generate logrotate.d entry {dropin.name}",
                content=dropin.content,
                dest=dropin_path(dropin.name),
                mode=CONFIG_MODE,
                user="root",
                group="root",
                sudo=True,
            )
        for name in plan.removals:
            yield op(
                files.file,
                name=f"Remove logrotate.d entry {name}",
                path=dropin_path(name),
                present=False,
                sudo=True,
            )

    return deploy


def timer(plan: LogrotatePlan) -> Deploy:
    """``Start logrotate``, then the hourly ``override.conf`` pair.

    Both halves vanish on a family the role gives no unit for (RedHat and
    Alpine, which rotate from cron): the empty ``service`` is the role's own
    ``when:``. The service task manages the timer unit itself, never restarted
    -- the role has no handler. The drop-in is ``systemd.dropin``'s whole-file
    ownership plus its daemon-reload (D6).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if not plan.service:
            return
        yield op(
            systemd.service,
            name="Start logrotate",
            service=plan.service,
            running=plan.running,
            enabled=plan.enabled,
            sudo=True,
        )
        if plan.hourly:
            yield op(
                systemd.dropin,
                name="Enable hourly logrotate",
                unit=plan.service,
                filename=HOURLY_DROPIN_NAME,
                content=HOURLY_DROPIN_CONTENT,
                sudo=True,
            )
        else:
            yield op(
                systemd.dropin,
                name="Disable hourly logrotate",
                unit=plan.service,
                filename=HOURLY_DROPIN_NAME,
                content="",  # required argument, unused when present=False
                present=False,
                sudo=True,
            )

    return deploy


# --- the role ----------------------------------------------------------------


def logrotate(v: VarsSet[LogrotateVars]) -> Deploy:
    """Install logrotate, write its configuration, and manage its timer.

    Args:
        v: The role's resolved variables, one :class:`LogrotateVars` per host
            (``resolve_vars(LogrotateVars, "logrotate", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`: one request wave, no barrier.
        The role publishes no outputs, so nothing composes it needs a return
        value for. A variable outside the role's model -- ``assert.yml``'s job --
        raises while ``resolve_vars`` runs, before any host is contacted (D2);
        the body itself raises nothing, and a missing ``reemote[templates]``
        extra surfaces as an ``ImportError`` when the first render runs.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # Built before the first request: the render is controller-side Python,
        # so it costs no wave and no host read.
        plan = logrotate_plan(hv, host.family)

        # One stream in the role's task order. No barrier sits inside it, so
        # nothing splits the wave and the package precedes the unit it starts.
        yield from install(host.family)(host)
        yield from configure(plan)(host)
        yield from timer(plan)(host)

    return deploy


__all__ = [
    "LogrotateEntry",
    "LogrotateVars",
    "logrotate",
]
