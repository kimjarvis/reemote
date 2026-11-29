# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Elasticsearch Curator role (migrated from ``geerlingguy.elasticsearch-curator``).
#
# Installs `Elasticsearch Curator <https://www.elastic.co/guide/en/elasticsearch/client/curator/current/index.html>`_
# -- the index-management CLI -- and schedules its actions: the distribution's
# pip package, the ``elasticsearch-curator`` and ``argparse`` pip installs, the
# configuration directory with ``curator.yml`` (the connection block) and
# ``action.yml`` (the delete-indices recipe), and one cron entry per configured
# job. :func:`elasticsearch_curator` is the whole task list and
# :class:`ElasticsearchCuratorVars` is ``defaults/main.yml``, bound from the
# inventory entry's ``elasticsearch_curator`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- the two
# families ``tasks/main.yml`` branches on (``ansible_facts.os_family ==
# 'Debian'`` runs ``setup-Debian.yml``, ``== 'RedHat'`` runs
# ``setup-RedHat.yml``, and everything after the include is family-agnostic).
# The README installs the role "on RedHat/CentOS or Debian/Ubuntu" and CI
# converges ``rockylinux9``, ``ubuntu2404`` and ``debian12``. No Alpine path
# exists -- no apk task, no ``vars/Alpine.yml``, no Alpine platform in
# ``meta/main.yml`` -- so a host outside the two families returns before its
# first ``yield`` and emits no requests, no barriers and no log lines at all:
# the Alpine hosts of a shared inventory are never contacted.
#
# The stream is one deploy body carrying the role's only two reads, each
# closing the wave whose requests depend on it, and **no checkpoint** -- the
# role ships no ``handlers/main.yml`` and nothing reads an outcome:
#
# 0. ``fact(LinuxDistribution)`` -- the Ubuntu 20.04 ``python3-wheel`` gate
#    (D6). A barrier-only wave: nothing can be built before it answers.
# 1. :func:`setup` (the gated wheel request, then the apt/dnf pip-package
#    request) and :func:`install` (the two ``pip.packages`` requests), closed by
#    ``fact(server.Home, user=<elevated account>)`` -- the home the
#    ``~/.curator`` default expands against (D2).
# 2. :func:`configure` -- the directory, the two rendered config files with
#    their mode companions, and one cron request per job.
#
# Three waves on either family, none of them empty but wave 0. The driver
# materializes and applies one request per host before pulling the next, so the
# role's own ordering holds *inside* a wave: the apt/dnf package lands ``pip3``
# before the pip requests run it, the wheel install precedes it just as
# ``setup-Debian.yml`` orders it, and the directory exists before the files are
# written into it. A ``dry=True`` preview parks on the wave-0 barrier and records
# it ``unknown until run``, so it shows the read and none of the writes.
#
# The role renders one control-side template -- ``defaults/main.yml``'s
# ``elasticsearch_curator_yaml`` is Jinja2 text -- so it needs
# :command:`pip install "reemote[templates]"` (jinja2 and PyYAML arrive through
# :mod:`reemote.roles._render`, imported inside the render functions).
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the tasks carry no ``become:`` -- upstream relies on the play's. reemote
#   has no play-level become, so every elevated request says ``sudo=True``
#   explicitly and the account is the inventory's ``privilege`` run-as user
#   (``sudo_user``, or ``su_user`` under ``su``, root when neither is set). That
#   account is also what the ``~`` of D2 expands against and whose crontab D5
#   writes, which is exactly how one become-scoped play behaved.
# * D2: ``config_directory`` defaults to ``~/.curator``, which Ansible tilde-
#   expanded in the become context. The body gathers
#   ``server.Home(elevated_user)`` and expands it control-side
#   (:func:`resolve_directory`, the ``composer`` precedent); an absolute value
#   is used as-is, and an unresolvable account raises before the config wave is
#   built, so nothing is half-written.
# * D3: ``copy: content=`` becomes the spool-and-install pair -- an
#   unprivileged transfer plus an elevated ``mkdir -p``/``cp``/``chmod``/``rm``
#   (transfers never elevate) -- and each install is followed by a
#   ``files.file`` request converging the ``0644`` mode Ansible's copy enforces
#   on every run, since ``files.install`` is idempotent on content alone (the
#   ``elasticsearch`` precedent). Neither task sets an owner upstream, so
#   neither passes ``user``/``group``: the elevated install owns them.
# * D4: the one ``copy`` task's two ``with_items`` become two requests, in the
#   item order (curator.yml, then action.yml).
# * D5: ``cron`` maps onto ``crontab.crontab``: ``name`` becomes ``cron_name``
#   (reemote's own ``# reemote-name=`` marker, the entry's identity, like
#   Ansible's ``NAME:`` comment), ``job`` becomes ``command``, ``state: absent``
#   becomes ``present=False``, ``day``/``weekday`` become ``day_of_month``/
#   ``day_of_week``, and a field the item omits -- which the role's
#   ``default('*')`` spells as ``*`` -- stays ``None``, reemote's ``*``. There
#   is no ``user=`` argument: which table is edited follows the request's
#   privilege (issue #46), so the elevated request lands in the D1 account's
#   table and the job's literal ``~`` keeps resolving to the same home D2
#   expanded. The idempotence read follows that same privilege (issue #86), which
#   is what lets the rerun report no change: before the fix an elevated request
#   wrote root's table while judging the login user's.
# * D6: ``setup-Debian.yml``'s Ubuntu-20.04-only ``python3-wheel`` task needs
#   the distribution and its major version, neither of which the inventory
#   declares, so it becomes the wave-0 ``fact(LinuxDistribution)`` barrier (the
#   ``apache``/``certbot`` precedent). The comparison is string-based, like
#   Ansible's ``distribution_major_version == '20'``: a host that reports no
#   version never matches. ``setup-RedHat.yml``'s ``enablerepo: epel`` is the
#   additive ``enable_repos`` spelling (the ``git`` precedent); the EPEL
#   repository itself stays the ``repo_epel`` role's job, as upstream's README
#   says.
# * D7: ``elasticsearch_curator_pip_executable``'s Jinja default
#   (``pip3 if pip_package.startswith('python3') else pip``) is
#   :func:`derive_executable`, consulted when :attr:`ElasticsearchCuratorVars.pip_executable`
#   is empty (the ``pip`` role's D5). Likewise the empty
#   :attr:`~ElasticsearchCuratorVars.version` and
#   :attr:`~ElasticsearchCuratorVars.pip_extra_args` reproduce the tasks'
#   ``default(omit)``: no ``==<version>`` pin, no ``--<args>``.
#   ``pip_extra_args`` is a variable the task reads that ``defaults/main.yml``
#   never defines -- it is migrated as an empty default rather than dropped.
# * D8: the ``argparse`` pip install is kept verbatim although every Python 3
#   interpreter has ``argparse`` in its standard library: it is a task of the
#   role, and dropping it would silently change what lands in site-packages.
#   Live-verified caveat: ``pip freeze`` -- the source of the ``PipPackages``
#   fact this request consults -- does not report the backport even once it is
#   installed (``pip show argparse`` finds it), so on such a host this request
#   reports *changed* on every pass.
#   Neither half of the role removes the PEP 668 ``EXTERNALLY-MANAGED`` marker
#   (upstream has no such task), so on a PEP 668 host (Ubuntu 23.04+) the pip
#   requests fail exactly as the play would; point
#   :attr:`~ElasticsearchCuratorVars.pip_extra_args` at
#   ``--break-system-packages``, or :attr:`~ElasticsearchCuratorVars.pip_executable`
#   at a virtualenv's pip, to install there anyway.
# * D9: ``curator.yml`` is rendered from the role's own template text with
#   Ansible's whitespace settings and a ``to_yaml`` filter that is PyYAML's
#   flow-style dump, so the bytes are what ``copy: content=`` wrote -- including
#   the blank line the filter's trailing newline leaves after ``hosts:``, and the
#   trailing space an empty ``http_auth`` leaves on its line (verified against
#   ansible-core's own ``Templar``). A custom :attr:`~ElasticsearchCuratorVars.yaml`
#   is rendered the same way, on an environment that defines ``to_yaml`` and
#   nothing else, under ``StrictUndefined``.
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..hosts import Host
from ..modules import apt, crontab, dnf, files, server
from ..modules import pip as pip_mod
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, fact

# --- role constants (defaults/main.yml + tasks/, both target families) --------

#: The families ``tasks/main.yml`` branches on: ``ansible_facts.os_family ==
#: 'Debian'`` (reemote's ``"Ubuntu"``) and ``== 'RedHat'`` (its ``"RedHat"``,
#: which also covers the CentOS/Rocky paths CI converges). Anything else --
#: Alpine included -- has no upstream path and hits the family guard.
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``tasks/main.yml`` task 1's pip package name, verbatim.
CURATOR_PACKAGE = "elasticsearch-curator"

#: ``tasks/main.yml`` task 2's pip package: the Python 2 era backport of the
#: standard-library module, kept because the role installs it (deviation D8).
ARGPARSE_PACKAGE = "argparse"

#: ``setup-Debian.yml`` task 1, gated on Ubuntu 20.04 (deviation D6).
WHEEL_PACKAGE = "python3-wheel"

#: The ``distribution_major_version`` the wheel gate compares as a string, like
#: Ansible's ``== '20'``.
WHEEL_UBUNTU_MAJOR = "20"

#: ``setup-RedHat.yml``'s ``enablerepo: epel`` (deviation D6).
EPEL_REPO = "epel"

#: ``tasks/main.yml``'s ``file: state=directory mode=0755`` and the two
#: ``copy: mode=0644`` tasks.
DIR_MODE = "0755"
CONF_MODE = "0644"

#: The two file names of the ``copy`` task's ``with_items`` (deviation D4).
CURATOR_FILE = "curator.yml"
ACTION_FILE = "action.yml"

#: ``defaults/main.yml``'s ``elasticsearch_curator_yaml``, verbatim -- Jinja2
#: text with the two holes :func:`render_curator_yaml` fills (deviation D9).
#: The trailing newline is what the YAML ``|`` block scalar gives the variable.
CURATOR_YAML_TEMPLATE = """---
client:
  hosts: {{ elasticsearch_curator_hosts | to_yaml }}
  url_prefix:
  use_ssl: False
  certificate:
  client_cert:
  client_key:
  ssl_no_validate: False
  http_auth: {{ elasticsearch_curator_http_auth }}
  timeout: 30
  master_only: False
logging:
  loglevel: INFO
  logfile:
  logformat: default
  blacklist: ['elasticsearch', 'urllib3']
"""

#: ``defaults/main.yml``'s ``elasticsearch_curator_action_yaml``, verbatim. The
#: template has no holes at all, so it is a plain constant -- the ``copy`` task
#: wrote these exact bytes.
ACTION_YAML = """---
actions:
  1:
    action: delete_indices
    options:
      ignore_empty_list: True
      disable_action: False
    filters:
    - filtertype: pattern
      kind: prefix
      value: logstash-
      exclude:
    - filtertype: age
      source: name
      direction: older
      timestring: '%Y.%m.%d'
      unit: days
      unit_count: 45
      exclude:
"""


# --- variables ---------------------------------------------------------------


class CuratorCronJob(BaseModel):
    """One ``elasticsearch_curator_cron_jobs`` list entry (the role's ``item``).

    Field names are the role's own -- ``day`` and ``weekday`` are translated at
    the request (deviation D5). A schedule field left out is ``None``, which
    ``crontab.crontab`` renders as ``*``, the same answer the role's
    ``| default('*')`` gives. Frozen, like every model of the role.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``item.name``: the cron marker comment, and the entry's identity.
    name: str
    #: ``item.job``: the command cron runs, kept literal (its ``~`` is the
    #: table owner's home at run time -- deviation D5).
    job: str
    #: ``item.minute``: ``*`` when unset.
    minute: str | int | tuple[str | int, ...] | None = None
    #: ``item.hour``: ``*`` when unset.
    hour: str | int | tuple[str | int, ...] | None = None
    #: ``item.day``: the day of the month, ``*`` when unset.
    day: str | int | tuple[str | int, ...] | None = None
    #: ``item.weekday``: the day of the week, ``*`` when unset.
    weekday: str | int | tuple[str | int, ...] | None = None
    #: ``item.month``: ``*`` when unset.
    month: str | int | tuple[str | int, ...] | None = None
    #: ``item.state``: ``absent`` removes the entry (``present`` by default, as
    #: the task's ``default('present')``).
    state: Literal["present", "absent"] = "present"

    @field_validator("minute", "hour", "day", "weekday", "month", mode="before")
    @classmethod
    def _normalize_schedule(cls, value: Any) -> Any:
        """A list of values becomes a tuple; anything else falls through."""
        if isinstance(value, (list, tuple)):
            return tuple(value)
        return value


class ElasticsearchCuratorVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``elasticsearch_curator`` role mapping, so ``http_auth``
    there sets :attr:`http_auth` and the pair reads as Ansible's
    ``elasticsearch_curator_http_auth``. The model is frozen, so it stays
    hashable through the deploy body (:class:`~reemote.rolevars.VarsSet` is
    closed over by the factory), and sequences are tuples, never lists.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``elasticsearch_curator_version``: the pin, appended as
    #: ``elasticsearch-curator==<version>``. Empty -- upstream's ``''`` -- omits
    #: it entirely (``default(omit)``, deviation D7).
    version: str = ""
    #: ``elasticsearch_curator_cron_jobs``: the entries to manage, in order.
    cron_jobs: tuple[CuratorCronJob, ...] = (
        CuratorCronJob(
            name="Run elasticsearch curator actions.",
            job="/usr/local/bin/curator ~/.curator/action.yml",
            minute=0,
            hour=1,
        ),
    )
    #: ``elasticsearch_curator_config_directory``: the directory the two files
    #: go in. The ``~`` is expanded against the elevated account's home after
    #: the barrier (deviation D2); an absolute path is used as-is.
    config_directory: str = "~/.curator"
    #: ``elasticsearch_curator_hosts``: the ``hosts:`` list ``curator.yml``
    #: renders (deviation D9).
    hosts: tuple[str, ...] = ("localhost:9200",)
    #: ``elasticsearch_curator_http_auth``: the ``user:pass`` string, interpolated
    #: unquoted -- empty leaves ``http_auth: `` with its trailing space.
    http_auth: str = ""
    #: ``elasticsearch_curator_yaml``: the curator.yml template text. Override
    #: it to replace the whole connection/logging block, as upstream's README
    #: invites; it is rendered with the ``to_yaml`` filter and nothing else.
    yaml: str = CURATOR_YAML_TEMPLATE
    #: ``elasticsearch_curator_action_yaml``: the action.yml content, written
    #: verbatim (no interpolation).
    action_yaml: str = ACTION_YAML
    #: ``elasticsearch_curator_pip_package``: the distro package providing pip.
    pip_package: str = "python3-pip"
    #: ``elasticsearch_curator_pip_executable``: the pip binary to drive. Empty
    #: derives it from :attr:`pip_package` (deviation D7).
    pip_executable: str = ""
    #: ``elasticsearch_curator_pip_extra_args``: appended to the curator
    #: ``pip install`` only (the argparse task passes no ``extra_args``).
    pip_extra_args: str = ""

    @field_validator("cron_jobs", "hosts", mode="before")
    @classmethod
    def _normalize_sequence(cls, value: Any) -> Any:
        """A list becomes a tuple; a non-sequence falls through for pydantic to reject."""
        if isinstance(value, (list, tuple)):
            return tuple(value)
        return value

    @field_validator("hosts")
    @classmethod
    def _entries_non_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Every host needs a non-empty ``host:port``; the empty tuple is valid."""
        if not all(isinstance(host, str) and host for host in value):
            raise ValueError("hosts must hold non-empty host:port strings")
        return value

    @field_validator("config_directory")
    @classmethod
    def _directory_non_empty(cls, value: str) -> str:
        """An empty directory would address the file names themselves."""
        if not value:
            raise ValueError("config_directory must be a non-empty path")
        return value


# --- frozen per-host plan ------------------------------------------------------


@dataclass(frozen=True)
class CuratorPlan:
    """One host's resolved targets, built by :func:`curator_plan`.

    Everything but the configuration directory is decided before a request is
    built -- the directory needs the ``Home`` barrier and so is resolved in the
    body (deviation D2). Frozen and hashable; under a per-host body it is a
    local, not a host-keyed dict.
    """

    #: Install :data:`WHEEL_PACKAGE` first (Ubuntu 20.04 only, D6).
    wheel: bool
    #: The distro package providing pip (``pip_package``).
    pip_package: str
    #: Pass :data:`EPEL_REPO` to ``dnf.packages`` (the RedHat branch only).
    epel: bool
    #: The pip executable, explicit or derived (D7).
    executable: str
    #: ``extra_install_args`` for the curator install, ``None`` when omitted (D7).
    extra_install_args: str | None
    #: ``elasticsearch-curator`` or ``elasticsearch-curator==<version>`` (D7).
    curator_spec: str
    #: The rendered curator.yml bytes (D9).
    curator_content: str
    #: The action.yml content, verbatim from the variables.
    action_content: str
    #: The cron entries, in order (D5).
    cron_jobs: tuple[CuratorCronJob, ...]


# --- pure helpers ------------------------------------------------------------


def elevated_user(host: Host) -> str:
    """The account ``sudo=True`` elevates to, which owns everything this role writes.

    reemote takes the run-as user from the inventory's ``privilege`` section
    (deviation D1), so the role reads it back the same way: ``sudo_user``, or
    ``su_user`` for an ``su``-escalating host, ``root`` when the inventory names
    nobody -- Ansible's ``become_user`` default, and the account whose ``~`` the
    role's ``~/.curator`` and the cron job's ``~`` both expanded to.
    """
    privilege = host.privilege or {}
    return privilege.get("sudo_user") or privilege.get("su_user") or "root"


def derive_executable(pip_package: str) -> str:
    """``pip3 if pip_package.startswith('python3') else pip`` (deviation D7).

    The role's ``defaults/main.yml`` Jinja expression, restated in Python; an
    explicit :attr:`ElasticsearchCuratorVars.pip_executable` overrides it, so
    this only answers the default (the ``pip`` role's D5).
    """
    return "pip3" if pip_package.startswith("python3") else "pip"


def needs_wheel(info: dict[str, Any]) -> bool:
    """Ansible's ``distribution == 'Ubuntu' and distribution_major_version == '20'``.

    Both halves of the role's ``when:`` list, from one ``LinuxDistribution``
    read. The major version is compared as text because Ansible compared the
    string ``distribution_major_version``: a host reporting no version (the
    ``None`` of an unreadable release file) never matches.
    """
    return info.get("name") == "Ubuntu" and str(info.get("major")) == WHEEL_UBUNTU_MAJOR


def resolve_directory(config_directory: str, home: str | None) -> str:
    """Expand ``config_directory`` against the elevated account's gathered home.

    An absolute path is used as-is; ``~`` and ``~/…`` become the home
    :func:`elevated_user` names. An unknown account (``Home`` answered ``None``)
    fails fast rather than inventing a path (deviation D2, the ``composer``
    precedent).
    """
    if not config_directory.startswith("~"):
        return config_directory
    if home is None:
        raise ValueError(
            f"cannot resolve config_directory {config_directory!r}: the home "
            "directory of the elevated user is unknown on the target"
        )
    if config_directory == "~":
        return home
    return home + config_directory[1:]


def to_yaml(value: Any) -> str:
    """Ansible's ``to_yaml`` filter, as the curator.yml template uses it.

    Ansible's own terse flow-style dump: PyYAML with ``default_flow_style=None``
    (a sequence of scalars therefore renders ``['a', 'b']`` on one line) and
    ``allow_unicode=True``. The trailing newline PyYAML appends is what makes
    the rendered file carry a blank line after ``hosts:``, so it is kept, not
    stripped (deviation D9). The PyYAML import goes through the roles' single
    render seam, inside the function, so importing the role stays clean without
    ``reemote[templates]``.
    """
    from ._render import yaml

    return yaml.dump(value, allow_unicode=True, default_flow_style=None)


def render_curator_yaml(template: str, hosts: tuple[str, ...], http_auth: str) -> str:
    """``elasticsearch_curator_yaml`` rendered, byte-for-byte as ``copy`` wrote it.

    The bundled default is the role's own template text with two holes: the
    ``hosts`` list through :func:`to_yaml` -- handed over as a ``list``, since
    PyYAML would otherwise emit a ``!!python/tuple`` tag -- and the
    ``http_auth`` string interpolated bare, which is why an empty one leaves the
    line's trailing space. ``jinja2_environment`` supplies Ansible's whitespace
    settings (``keep_trailing_newline``, so the block scalar's final newline
    survives) and ``StrictUndefined``; the seam deliberately ships no Ansible
    filters, so ``to_yaml`` is registered here (the ``kubernetes`` precedent).
    """
    from ._render import jinja2_environment

    environment = jinja2_environment()
    environment.filters["to_yaml"] = to_yaml
    return environment.from_string(template).render(
        elasticsearch_curator_hosts=list(hosts),
        elasticsearch_curator_http_auth=http_auth,
    )


def curator_plan(
    hv: ElasticsearchCuratorVars, info: dict[str, Any], family: str
) -> CuratorPlan:
    """Freeze everything the two barrier-independent waves need.

    Pure: the distribution read (``info``) answers the wheel gate, the rest
    comes from the resolved variables. The configuration directory is not here
    -- it needs the ``Home`` barrier -- and neither file's *path* can be decided
    before it, so the plan carries the two contents and the body supplies the
    directory.
    """
    return CuratorPlan(
        wheel=family == "Ubuntu" and needs_wheel(info),
        pip_package=hv.pip_package,
        epel=family == "RedHat",
        executable=hv.pip_executable or derive_executable(hv.pip_package),
        extra_install_args=hv.pip_extra_args or None,
        curator_spec=(
            f"{CURATOR_PACKAGE}=={hv.version}" if hv.version else CURATOR_PACKAGE
        ),
        curator_content=render_curator_yaml(hv.yaml, hv.hosts, hv.http_auth),
        action_content=hv.action_yaml,
        cron_jobs=hv.cron_jobs,
    )


# --- the deploy stages (each returns a per-host generator) -------------------


def setup(plan: CuratorPlan, family: str) -> Deploy:
    """``tasks/setup-Debian.yml`` / ``tasks/setup-RedHat.yml``: the pip package.

    The Ubuntu branch is the role's two apt tasks in order -- the gated
    ``python3-wheel`` install first (D6), then ``pip_package`` -- and the
    RedHat branch is the single ``yum`` task with ``enablerepo: epel`` rendered
    additively as ``enable_repos``. Neither setup task refreshes metadata
    upstream, so neither request does; both elevate (D1).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if family == "RedHat":
            yield op(
                dnf.packages,
                name="Ensure pip is installed.",
                packages=(plan.pip_package,),
                enable_repos=(EPEL_REPO,),
                sudo=True,
            )
            return

        if plan.wheel:
            yield op(
                apt.packages,
                name="Ensure wheel is installed (Ubuntu 20.04).",
                packages=(WHEEL_PACKAGE,),
                sudo=True,
            )
        yield op(
            apt.packages,
            name="Ensure pip is installed.",
            packages=(plan.pip_package,),
            sudo=True,
        )

    return deploy


def install(plan: CuratorPlan) -> Deploy:
    """``tasks/main.yml``'s two pip tasks: Curator itself, then argparse.

    Two ``pip.packages`` requests in the role's order, each naming the derived
    executable (D7) and elevating (D1). Only the first carries
    ``extra_install_args`` -- the argparse task passes no ``extra_args``. Both
    are fact-gated by ``PipPackages``, so a converged host's pair reports no
    change; the curator request pins only when
    :attr:`ElasticsearchCuratorVars.version` is non-empty (D7).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            pip_mod.packages,
            name="Install Elasticsearch Curator via pip.",
            packages=(plan.curator_spec,),
            pip=plan.executable,
            extra_install_args=plan.extra_install_args,
            sudo=True,
        )
        yield op(
            pip_mod.packages,
            name="Install required dependency.",
            packages=(ARGPARSE_PACKAGE,),
            pip=plan.executable,
            sudo=True,
        )

    return deploy


def configure(plan: CuratorPlan, directory: str) -> Deploy:
    """``tasks/main.yml``'s directory, the two-file copy loop and the cron loop.

    The directory request converges mode and existence on its own; each file is
    the spool-and-install plus the mode companion D3 describes, named after the
    item so the two requests of one task stay distinct (D4). The cron requests
    come last, one per item, with the schedule fields and ``cron_name`` mapped
    by D5. Every request elevates: the directory is the D1 account's, and the
    table the entries land in is that account's too.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.directory,
            name="Ensure configuration directory exists.",
            path=directory,
            mode=DIR_MODE,
            sudo=True,
        )
        for file_name, content in (
            (CURATOR_FILE, plan.curator_content),
            (ACTION_FILE, plan.action_content),
        ):
            path = f"{directory}/{file_name}"
            yield op(
                files.install,
                name=f"Write curator.yml and action.yml to configuration directory ({file_name}).",
                content=content,
                dest=path,
                mode=CONF_MODE,
                sudo=True,
            )
            # The mode the copy task enforces on every run; files.install
            # compares content alone, so this companion converges drift (D3).
            yield op(
                files.file,
                name=f"Set {file_name} attributes.",
                path=path,
                mode=CONF_MODE,
                sudo=True,
            )
        for job in plan.cron_jobs:
            yield op(
                crontab.crontab,
                name=f"Configure cron jobs for Elasticsearch Curator ({job.name})",
                command=job.job,
                cron_name=job.name,
                present=job.state == "present",
                minute=job.minute,
                hour=job.hour,
                day_of_month=job.day,
                day_of_week=job.weekday,
                month=job.month,
                sudo=True,
            )

    return deploy


# --- the role ----------------------------------------------------------------


def elasticsearch_curator(v: VarsSet[ElasticsearchCuratorVars]) -> Deploy:
    """Install Elasticsearch Curator with pip and schedule its actions, two families.

    Args:
        v: The role's resolved variables, one :class:`ElasticsearchCuratorVars`
            per host (``resolve_vars(ElasticsearchCuratorVars,
            "elasticsearch_curator", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return; a composing role sequences it
        with ``yield from scoped("elasticsearch_curator", elasticsearch_curator(v))(host)``.

    Raises:
        ValueError: A role variable is invalid (raised by pydantic while the
            variables are resolved, before any host is contacted), or
            ``config_directory`` starts with ``~`` for an account whose home
            cannot be read -- raised right after the ``Home`` barrier and
            before the first request of the configuration wave is built, so
            nothing is half-written.
        ImportError: The ``reemote[templates]`` extra is missing. The render
            happens while the first request wave is planned, so the failure
            arrives at the moment the consumer needs the extra.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in TARGET_FAMILIES:
            # Ahead of even the variable lookup: an off-target host publishes
            # nothing at all (rule 7).
            return
        hv = v.for_host(host)

        # Wave 0: the read the Ubuntu wheel gate needs (D6). It gates a request
        # of the next wave, so this wave carries no request of its own.
        info = yield fact(LinuxDistribution, name="distribution")
        plan = curator_plan(hv, info, host.family)

        # Wave 1: setup-<OS>.yml, then the two pip tasks -- the package request
        # lands the executable the pip requests run, since the driver applies a
        # request before pulling the next. The wave closes on the home the
        # ``~/.curator`` default expands against (D2).
        yield from setup(plan, host.family)(host)
        yield from install(plan)(host)
        home = yield fact(server.Home, user=elevated_user(host), name="elevated home")

        # Wave 2: the configuration directory, the two files and the cron
        # entries. The mode companions ride with their installs, and the last
        # task of the role is the cron loop (D5).
        directory = resolve_directory(hv.config_directory, home)
        yield from configure(plan, directory)(host)

    return deploy


__all__ = [
    "CuratorCronJob",
    "ElasticsearchCuratorVars",
    "elasticsearch_curator",
]
