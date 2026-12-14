# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Solr role (migrated from ``geerlingguy.solr``).
#
# Installs Apache Solr from its release tarball on Ubuntu and RedHat hosts:
# the ``solr`` group/user (``tasks/user.yml``, gated by ``solr_create_user``),
# the ``lsof``/``acl``/``sudo`` dependencies and the family's service-wrapper
# packages, the tarball download and extraction into the workspace, the
# upstream ``install_solr_service.sh`` script, the started/enabled service,
# the five ``lineinfile`` edits of ``tasks/configure.yml`` (applied as one
# ``files.transform``), the on-target core creation of ``tasks/cores.yml`` and
# the ``tasks/trim-fat.yml`` cleanup; a config change queues the role's one
# handler, ``restart solr`` (sleep 5). :func:`solr` is the whole task list and
# the handler, :class:`SolrVars` is ``defaults/main.yml``, bound from the
# inventory entry's ``solr`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family -- the role's
# ``meta/main.yml`` names RedHat and Debian families (Ubuntu included) and its
# ``install.yml`` carries explicit RedHat/Debian branches; there is no Alpine
# branch anywhere, so an off-target host returns before its first ``yield``,
# emitting no requests, no barriers and no log lines at all.
#
# The stream (design doc section 4) runs, per host:
#
# 0. :func:`accounts` -- the group/user pair -- closed by
#    ``fact(LinuxDistribution)``, the read the wrapper-package branch dispatches on.
# 1. The dependency and wrapper ``packages`` requests, closed by
#    ``fact(FileExists, install_path/bin/solr)`` -- the ``stat`` gate of
#    ``main.yml`` and the ``creates=`` of the install script, merged into one
#    read (D2).
# 2. Only on a not-installed host: :func:`fetch` (the tarball download and the
#    extraction) plus the ``act(Shell)`` run of ``install_solr_service.sh`` --
#    the act closes the wave, so the tree is on disk before the script runs.
#    On RedHat the stop/daemon-reload workaround follows the script, in the
#    role's own order.
# 3. The service request and :func:`configure` (the transform and its mode
#    companion) -- closed by ``checkpoint("configure done")``, the role's
#    ``notify: restart solr`` read.
# 4. :func:`handler` (the restart, only on the notified hosts), then
#    :func:`create_cores` (the ``curl`` probe act, and per missing core a
#    directory request plus one ``sudo -u`` act chain), then :func:`trim`.
#
# Prerequisites: Solr itself needs a Java runtime -- the Ansible README defers
# that to ``geerlingguy.java``, and the migrated answer is to compose the
# shipped :func:`~reemote.roles.java.java` role in the parent deploy, as
# ``elasticsearch`` documents. The role never installed Java, so neither does
# this one. The core probe additionally needs ``curl`` on the target, which the
# dependency request installs (D9).
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the family guard is the body's opening ``if``, not a ``when=`` on
#   every task; ``ansible_os_family == 'Debian'`` in ``install.yml`` maps to
#   the ``"Ubuntu"`` target family (the only Debian-family target migrated).
# * D2: ``main.yml``'s ``stat`` of ``install_path`` (gating download and
#   extraction) and the install script's ``creates=`` of
#   ``install_path/bin/solr`` merge into one ``fact(FileExists)`` barrier on
#   the ``bin/solr`` path gating the whole install branch. The stricter gate
#   is also the *load-bearing* one: ``files.download_url``'s content read-back
#   runs unprivileged, and the default workspace ``/root`` (mode ``0700``) is
#   unreadable to the login user, so a content-only gate there would re-fetch
#   on every pass; behind this barrier a converged host emits no download, no
#   extraction and no script at all.
# * D3: the ``get_url`` + ``unarchive(copy: false)`` pair becomes
#   ``files.download_url`` (the tarball, which ``install_solr_service.sh`` takes
#   as its argument) plus ``files.unarchive`` whose ``src`` is the *URL*, not
#   the downloaded remote path -- an ``unarchive`` remote-path source is
#   validated with a login-user read that ``/root`` blocks. The tarball is
#   therefore fetched twice (control-side in each operation); both fetches are
#   inside the D2 branch, so a converged host performs neither.
# * D4: the install-script ``command`` becomes an ``act(Shell)`` barrier whose
#   ``Result`` the body checks: a non-zero exit raises
#   :class:`~reemote.CommandError` (the role had no ``failed_when`` there),
#   while the RHEL stop-workaround act deliberately tolerates any exit
#   (``failed_when: false``). ``creates=`` needs no in-operation gate because
#   the D2 barrier already decided the branch.
# * D5: ``version`` comparisons parse the (validated) dotted-digits version
#   into an int tuple. Ansible's ``is version(...)`` tolerated arbitrary
#   strings and its ``distribution_version >= '9'``-style *string* compares
#   were lexicographic (``'10' < '9'``); the int compare is what the role
#   always meant, and a version the parser rejects -- including the ``< 5``
#   majors, whose include gates make the role dead code -- fails at
#   ``resolve_vars`` time instead.
# * D6: ``ansible_service_mgr == 'systemd'`` is assumed on both target
#   families (every supported Ubuntu and RHEL 7+ release ships systemd; the
#   RHEL ``>= 7`` string gate of the workaround reads the gathered
#   :class:`~reemote.modules.server.LinuxDistribution` ``major`` instead of
#   ``distribution_version``).
# * D7: ``configure.yml``'s five ``lineinfile`` tasks (one ``state: absent``
#   removal, four ``state: present`` pairs) become a single
#   ``files.transform`` of the whole file -- the same fixpoint semantics, one
#   spool-and-install write -- plus a ``files.file`` mode companion: the
#   transform's idempotence is content-only, and the role's ``mode: 0644``
#   arg means Ansible also reported a change on a mode drift. Both names
#   notify (in the role the removal task and the ``with_items`` task both
#   carried ``notify``, and the companion stands in for the same task).
# * D8: the ``notify: restart solr`` fan-in is the
#   ``checkpoint``/``changed_hosts``/``restart_handler(sleep=5)`` recipe. The
#   restart lands *before* core creation: Ansible flushed the implicit
#   end-of-play handler after ``cores.yml`` ran, so a changed ``SOLR_PORT``
#   left the probe and creation talking to the old-configured server;
#   flushing right after ``configure.yml`` (which is what an explicit
#   ``meta: flush_handlers`` there would have done) makes the core loop
#   address the port the config just set. ``solr_restart_handler_enabled``
#   gates the handler deploy, exactly as the handler's ``when:``.
# * D9: ``uri: return_content`` runs on the *target* here as
#   ``act(Shell, "curl -s ...")`` (Ansible ran the module with the target's
#   Python urllib), so ``curl`` is added to the dependency list -- new, but
#   strictly closer to the role's stated need than a probe that cannot run.
#   The membership test stays a substring check on the response body, faithful
#   to ``item not in solr_cores_current.content`` (the role never parsed the
#   JSON's ``status`` keys), and ``become_user: solr`` on the two core
#   commands becomes ``sudo -u solr`` inside the elevated act (the
#   postgresql precedent), the two commands ``&&``-chained into the
#   task sequence Ansible ran.
# * D10: ``trim-fat.yml``'s workspace cleanup (the tarball and the extracted
#   directory, under ``/root`` by default) becomes one ``rm -f``/``rm -rf``
#   act, emitted only on the fresh-install branch: a ``files.file`` removal
#   cannot see inside ``/root`` (its ``File`` fact reads ``None`` for the
#   login user and reports "already absent"), and on a converged host the
#   files are already gone. The ``solr_remove_cruft`` paths under
#   ``install_path`` stay declarative ``files.file(present=False,
#   force=True)`` requests.
# * D11: the templated defaults (``solr_group={{ solr_user }}``,
#   ``install_path=/opt/{{ solr_service_name }}``,
#   ``home=/var/{{ solr_service_name }}``,
#   ``config_file=/etc/default/{{ solr_service_name }}.in.sh`` and the
#   version-gated ``default_core_path``) become empty-string sentinels on
#   :class:`SolrVars`, derived in :func:`solr_plan`; an explicit value
#   overrides, as in Ansible.
# * D12: ``when: solr_cores is defined`` gates the core loop on a non-empty
#   :attr:`SolrVars.cores` tuple (the typed field always "exists"); the
#   string ``solr_port`` default is a typed ``int``.
# """

import re
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import CommandError, Host
from ..modules import apt, dnf, files, server, systemd
from ..modules.files import FileExists
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, fact

# --- role constants (defaults/main.yml + tasks/install.yml) -------------------

#: The families the role supports: ``meta/main.yml`` names RedHat and Debian
#: (Ubuntu is the migrated Debian-family target), and ``install.yml`` carries
#: ``os_family`` branches for both. There is no Alpine branch, so Alpine is
#: off-target and skipped whole by the body's guard.
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``install.yml`` task 1: ``package: name=[lsof, acl, sudo]``. ``curl`` is
#: added for the core probe (D9); the ``acl`` package backs the script's
#: setfacl use and ``sudo`` the ``sudo -u`` core commands need anyway.
DEPENDENCIES = ("lsof", "acl", "sudo", "curl")

#: ``install.yml``'s service-wrapper branches, one per family/release: the
#: ``service``/``chkconfig`` shims ``install_solr_service.sh`` drives.
UBUNTU_WRAPPER = ("init-system-helpers",)
RHEL9_WRAPPER = ("initscripts-service", "chkconfig")
RHEL78_WRAPPER = ("initscripts", "chkconfig")

#: The lowest Solr major the role's task graph can actually service (D5):
#: below 5 the ``install.yml``/``configure.yml`` includes never run, so the
#: service and core tasks address a server that was never installed.
MIN_MAJOR = 5

#: ``configure.yml``'s two template args: the removal task's ``regexp`` and
#: the ``mode: 0644`` both tasks carry.
HEAP_REMOVAL_REGEXP = "^SOLR_HEAP"
CONFIG_MODE = "0644"

#: The handler's ``sleep: 5`` (seconds between stop and start).
HANDLER_SLEEP = 5

#: The two configure-stage names that queue ``restart solr`` (D7): the
#: transform stands for the role's five ``lineinfile`` tasks, the companion
#: for the same tasks' ``mode`` enforcement.
NOTIFY_RESTART = frozenset(
    {
        "Apply Solr configuration changes",
        "Set Solr configuration file attributes",
    }
)

# --- variables ---------------------------------------------------------------


class SolrVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``solr`` role mapping, so ``version`` there sets
    :attr:`version`. The model is frozen and hashable, and sequences are
    tuples, never lists.

    The five fields whose Ansible defaults interpolate other fields
    (:attr:`group`, :attr:`install_path`, :attr:`home`, :attr:`config_file`,
    :attr:`default_core_path`) use ``""`` as their *sentinel*: an empty value
    is derived from the service name and version by :func:`solr_plan` (D11),
    any explicit value wins exactly as a role-var override did.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``solr_workspace``: the directory the tarball is downloaded to and
    #: extracted into. The ``/root`` default is why the install branch is
    #: gated by a barrier rather than an in-operation content check (D2, D3).
    workspace: str = "/root"
    #: ``solr_create_user``: whether ``tasks/user.yml`` runs at all.
    create_user: bool = True
    #: ``solr_user``: the service user the install script is handed.
    user: str = "solr"
    #: ``solr_group``: ``""`` takes the user's name (D11).
    group: str = ""
    #: ``solr_version``: dotted digits (one to three parts); the major picks
    #: the ``lucene``/``solr`` mirror path, the default core configset and
    #: the install script's ``-n``/``-f`` flags (D5).
    version: str = "9.11.0"
    #: ``solr_mirror``: the Apache dist mirror root (no trailing slash).
    mirror: str = "https://archive.apache.org/dist"
    #: ``solr_remove_cruft``: the opt-in removal of the ``docs`` and
    #: ``example`` trees under the install path.
    remove_cruft: bool = False
    #: ``solr_service_manage``: whether the started/enabled task runs.
    service_manage: bool = True
    #: ``solr_service_name``: the unit name, and the base of the derived
    #: install path, home and config file defaults (D11).
    service_name: str = "solr"
    #: ``solr_service_state``: only ``started``/``stopped`` are migratable
    #: (the upstream defaults' two values).
    service_state: Literal["started", "stopped"] = "started"
    #: ``solr_install_dir``: the ``-i`` the script unpacks under.
    install_dir: str = "/opt"
    #: ``solr_install_path``: ``""`` takes ``/opt/<service_name>`` (D11).
    install_path: str = ""
    #: ``solr_home``: ``""`` takes ``/var/<service_name>`` (D11); the
    #: script's ``-d`` and the core data root.
    home: str = ""
    #: ``solr_connect_host``: the core-probe URL's host.
    connect_host: str = "localhost"
    #: ``solr_port``: the script's ``-p``, the ``SOLR_PORT`` line, the probe
    #: URL port and the create command's ``-p``.
    port: int = Field(default=8983, ge=1, le=65535)
    #: ``solr_xms``/``solr_xmx``: the two heap sizes of ``SOLR_JAVA_MEM``.
    xms: str = "256M"
    xmx: str = "512M"
    #: ``solr_timezone``: the ``SOLR_TIMEZONE`` line.
    timezone: str = "UTC"
    #: ``solr_opts``: the ``SOLR_OPTS`` line's value, verbatim (its literal
    #: ``$SOLR_OPTS`` reaches the file unexpanded -- a self-referencing
    #: default the upstream shipped, preserved).
    opts: str = "$SOLR_OPTS -Dlog4j2.formatMsgNoLookups=true"
    #: ``solr_cores``: the cores to create; an empty tuple skips
    #: ``tasks/cores.yml`` whole (D12).
    cores: tuple[str, ...] = ("collection1",)
    #: ``solr_default_core_path``: ``""`` takes the version-gated default --
    #: the ``example/files/conf`` tree below 7, the ``_default`` configset
    #: from 7 on (D11).
    default_core_path: str = ""
    #: ``solr_config_file``: ``""`` takes
    #: ``/etc/default/<service_name>.in.sh`` (D11).
    config_file: str = ""
    #: ``solr_restart_handler_enabled``: the handler's own ``when:``.
    restart_handler_enabled: bool = True

    @field_validator("cores", mode="before")
    @classmethod
    def _normalize_cores(cls, value: Any) -> Any:
        """A YAML list arrives as a list; freeze it to a tuple."""
        if isinstance(value, (list, tuple)):
            return tuple(value)
        return value

    @field_validator("version")
    @classmethod
    def _version_is_dotted_digits(cls, value: str) -> str:
        """One to three numeric parts (D5): the ``>= MIN_MAJOR`` and the
        ``6.3.0``/``5.4.0`` flag gates compare int tuples, so an Ansible
        ``is version``-compatible string is required up front, at
        ``resolve_vars`` time rather than mid-deploy."""
        if not re.fullmatch(r"\d+(\.\d+){0,2}", value):
            raise ValueError(
                f"version {value!r} is not dotted digits (one to three numeric parts)"
            )
        major = int(value.split(".")[0])
        if major < MIN_MAJOR:
            raise ValueError(
                f"Solr {value} predates the role's own include gates (major >= "
                f"{MIN_MAJOR}); its task graph is a no-op install"
            )
        return value

    @field_validator("mirror")
    @classmethod
    def _mirror_root(cls, value: str) -> str:
        """A trailing slash would double into the tarball URL."""
        return value.rstrip("/")

    @field_validator(
        "workspace",
        "user",
        "service_name",
        "install_dir",
        "connect_host",
        "xms",
        "xmx",
        "timezone",
    )
    @classmethod
    def _non_empty(cls, value: str) -> str:
        """An empty workspace/user/service name is a typo, not 'unset'."""
        if not value:
            raise ValueError("must be a non-empty string")
        return value


# --- pure helpers ------------------------------------------------------------


def parse_version(version: str) -> tuple[int, int, int]:
    """The validated dotted-digits string as a 3-part int tuple.

    ``is version('6.3.0', '>=')`` comparisons (D5) become tuple compares, so
    ``9.11`` reads as ``(9, 11, 0)`` -- the value Ansible padded to itself.
    """
    parts = [int(part) for part in version.split(".")]
    parts += [0] * (3 - len(parts))
    return parts[0], parts[1], parts[2]


def tarball_url(v: SolrVars, major: int) -> str:
    """``main.yml``'s ``solr_project_mirror`` set_fact pair plus the
    ``get_url: url=``: pre-9 releases live under ``<mirror>/lucene``, 9+ under
    ``<mirror>/solr``."""
    project = "lucene" if major < 9 else "solr"
    return f"{v.mirror}/{project}/solr/{v.version}/solr-{v.version}.tgz"


def default_core_path(v: SolrVars, install_path: str, major: int) -> str:
    """The templated ``solr_default_core_path`` default (D11): the comment in
    ``defaults/main.yml`` is the reason for the gate -- Solr 7+ ships the
    ``_default`` configset because the old example config needs Nashorn."""
    if v.default_core_path:
        return v.default_core_path
    if major < 7:
        return f"{install_path}/example/files/conf/"
    return f"{install_path}/server/solr/configsets/_default/conf/"


def wrapper_packages_for(family: str, info: dict[str, Any]) -> tuple[str, ...]:
    """``install.yml``'s three service-wrapper tasks, from the family and the
    gathered distribution major (D6).

    The RHEL compare is Ansible's ``distribution_version.split('.')[0] >= '9'``
    made numeric (D5); a non-numeric or missing major reads as ``0``, taking
    the pre-9 wrapper pair exactly like the role's string compare did for
    releases below ``9``.
    """
    if family != "RedHat":
        return UBUNTU_WRAPPER
    try:
        major = int(info.get("major"))
    except (TypeError, ValueError):
        major = 0
    return RHEL9_WRAPPER if major >= 9 else RHEL78_WRAPPER


def config_pairs(v: SolrVars) -> tuple[tuple[str, str], ...]:
    """``configure.yml``'s ``with_items`` list: the four regexp/line pairs."""
    return (
        (r"^.?SOLR_JAVA_MEM=", f'SOLR_JAVA_MEM="-Xms{v.xms} -Xmx{v.xmx}"'),
        (r"^SOLR_PORT=", f'SOLR_PORT="{v.port}"'),
        (r"^.?SOLR_TIMEZONE=", f'SOLR_TIMEZONE="{v.timezone}"'),
        (r"^.?SOLR_OPTS=", f'SOLR_OPTS="{v.opts}"'),
    )


def config_transform(pairs: tuple[tuple[str, str], ...]) -> Callable[[str | None], str]:
    """The five ``lineinfile`` tasks of ``configure.yml`` as one transform (D7).

    Built once per host, in :func:`solr_plan`, so the callable the request
    carries is stable for the whole run. The ``state: absent`` task runs first
    (every ``^SOLR_HEAP`` line is dropped), then each present-pair with
    Ansible's ``lineinfile`` semantics: an exact line already present is a
    no-op, otherwise the LAST regexp match is replaced, or the line is
    appended. The composition is a fixpoint.
    """
    removal = re.compile(HEAP_REMOVAL_REGEXP)
    edits = tuple((re.compile(regexp), line) for regexp, line in pairs)

    def transform(current: str | None) -> str:
        lines = [line for line in (current or "").splitlines() if not removal.search(line)]
        for pattern, line in edits:
            if line in lines:
                continue
            last = None
            for index, candidate in enumerate(lines):
                if pattern.search(candidate):
                    last = index
            if last is not None:
                lines[last] = line
            else:
                lines.append(line)
        return "\n".join(lines) + "\n"

    return transform


@dataclass(frozen=True)
class SolrPlan:
    """One host's resolved install targets: every path, URL and command the
    stream builds its requests from, frozen after the D11 defaults resolve."""

    workspace: str
    user: str
    group: str
    version: tuple[int, int, int]
    tarball_url: str
    tgz_path: str
    src_dir: str
    creates_path: str
    install_dir: str
    install_path: str
    installed_check: str
    home: str
    service_name: str
    service_state: str
    service_manage: bool
    create_user: bool
    connect_host: str
    port: int
    config_file: str
    config_transform: Callable[[str | None], str]
    default_core_path: str
    cores: tuple[str, ...]
    remove_cruft: bool
    restart_handler_enabled: bool


def solr_plan(v: SolrVars) -> SolrPlan:
    """Resolve the templated defaults (D11) and freeze the per-host plan."""
    version = parse_version(v.version)
    major = version[0]
    install_path = v.install_path or f"/opt/{v.service_name}"
    filename = f"solr-{v.version}"
    return SolrPlan(
        workspace=v.workspace,
        user=v.user,
        group=v.group or v.user,
        version=version,
        tarball_url=tarball_url(v, major),
        tgz_path=f"{v.workspace}/{filename}.tgz",
        src_dir=f"{v.workspace}/{filename}",
        creates_path=f"{v.workspace}/{filename}/bin/install_solr_service.sh",
        install_dir=v.install_dir,
        install_path=install_path,
        installed_check=f"{install_path}/bin/solr",
        home=v.home or f"/var/{v.service_name}",
        service_name=v.service_name,
        service_state=v.service_state,
        service_manage=v.service_manage,
        create_user=v.create_user,
        connect_host=v.connect_host,
        port=v.port,
        config_file=v.config_file or f"/etc/default/{v.service_name}.in.sh",
        config_transform=config_transform(config_pairs(v)),
        default_core_path=default_core_path(v, install_path, major),
        cores=v.cores,
        remove_cruft=v.remove_cruft,
        restart_handler_enabled=v.restart_handler_enabled,
    )


def install_script_command(plan: SolrPlan) -> str:
    """``install.yml``'s ``command`` verbatim (D4): the extracted script, the
    tarball argument and the ``-i/-d/-u/-s/-p`` flags, plus the ``-n``
    (no-autostart, 6.3.0+) and ``-f`` (5.4.0+) version flags. The
    ``creates=`` is the D2 barrier's job, not the command's."""
    flags = [
        plan.creates_path,
        plan.tgz_path,
        f"-i {plan.install_dir}",
        f"-d {plan.home}",
        f"-u {plan.user}",
        f"-s {plan.service_name}",
        f"-p {plan.port}",
    ]
    if plan.version >= (6, 3, 0):
        flags.append("-n")
    if plan.version >= (5, 4, 0):
        flags.append("-f")
    return " ".join(flags)


def core_command(plan: SolrPlan, core: str) -> str:
    """``cores.yml``'s two ``become_user: solr`` commands as one ``&&`` chain:
    the configset ``cp -r`` and ``bin/solr create`` (D9).

    The upstream role's cp task has a ``creates=.../conf`` gate that is
    satisfied by the preceding ``file`` task, meaning it is normally skipped
    on a re-run.  The directory creation in this role targets the parent
    ``{home}/data/{core}`` (owned solr:solr), so the cp can write ``conf/``
    into it; after that the ``solr create`` API call finds its config.
    """
    cp = f"sudo -u {plan.user} cp -r {plan.default_core_path} {plan.home}/data/{core}/"
    create = (
        f"sudo -u {plan.user} {plan.install_path}/bin/solr create -c {core} -p {plan.port}"
    )
    return f"{cp} && {create}"


# --- the stage deploys --------------------------------------------------------


def accounts(plan: SolrPlan) -> Deploy:
    """``tasks/user.yml``: the group, then the user with that primary group.

    ``busybox=False`` is explicit: both target families (Ubuntu, RedHat)
    always ship shadow-utils; an optional ``/usr/bin/busybox`` package on
    an Ubuntu host must not trigger the BusyBox backend heuristic.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            server.group,
            name="Ensure Solr group exists",
            group=plan.group,
            busybox=False,
            sudo=True,
        )
        yield op(
            server.user,
            name="Ensure Solr user exists",
            user=plan.user,
            group=plan.group,
            busybox=False,
            sudo=True,
        )

    return deploy


def packages(names: tuple[str, ...], name: str) -> Deploy:
    """A generic ``package: state=present`` task, family-dispatched (the
    role's neutral module name maps to ``apt.packages``/``dnf.packages``, the
    elasticsearch precedent)."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            dnf.packages if host.family == "RedHat" else apt.packages,
            name=name,
            packages=names,
            present=True,
            sudo=True,
        )

    return deploy


def fetch(plan: SolrPlan) -> Deploy:
    """``main.yml``'s ``Download Solr`` + ``Expand Solr`` pair (D3): the
    tarball lands at ``<workspace>/solr-<version>.tgz`` -- the install
    script's argument -- and the tree is extracted behind the operation's own
    ``creates=`` gate, so a re-run of the branch never unpacks twice."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.download_url,
            name="Download Solr",
            url=plan.tarball_url,
            dest=plan.tgz_path,
            sudo=True,
        )
        yield op(
            files.unarchive,
            name="Expand Solr",
            src=plan.tarball_url,
            dest=plan.workspace,
            creates=plan.creates_path,
            sudo=True,
        )

    return deploy


def run_install_script(plan: SolrPlan) -> Deploy:
    """``install.yml``'s script run and the RHEL workaround, in task order.

    The script act raises on a non-zero exit (D4); the workaround's stop act
    runs only on RedHat and tolerates any exit (``failed_when: false`` -- a
    service the script autostarted is rare with ``-n``, and the role never
    cared), followed by the unconditional ``daemon_reload`` systemd task.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        command = install_script_command(plan)
        result = yield act(Shell, command=command, name="Run Solr installation script", sudo=True)
        if result["exit_status"] != 0:
            raise CommandError(
                host.name, command, result["exit_status"], result["stderr"]
            )
        if host.family == "RedHat":
            yield act(
                Shell,
                command=f"service {plan.service_name} stop",
                name="Ensure solr is stopped (RHEL workaround)",
                sudo=True,
            )
            yield op(
                systemd.daemon_reload,
                name="Run systemd daemon_reload (RHEL workaround)",
                sudo=True,
            )

    return deploy


def configure(plan: SolrPlan) -> Deploy:
    """``tasks/configure.yml`` as the D7 pair: the whole-file transform (both
    notifying names) and the mode companion. ``/etc/default`` is root-owned,
    so the transform runs through the spool-and-install path with
    ``sudo=True``; an absent config file is a change (``transform(None)``
    produces the four lines), exactly as ``lineinfile`` would create it."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.transform,
            name="Apply Solr configuration changes",
            path=plan.config_file,
            transform=plan.config_transform,
            mode=CONFIG_MODE,
            sudo=True,
        )
        yield op(
            files.file,
            name="Set Solr configuration file attributes",
            path=plan.config_file,
            mode=CONFIG_MODE,
            sudo=True,
        )

    return deploy


def create_cores(plan: SolrPlan) -> Deploy:
    """``tasks/cores.yml``: the probe act, then per missing core the conf
    directory and the ``sudo -u solr`` command chain (D9).

    The probe's ``Result`` is data, so the body raises on a non-zero exit --
    Ansible's ``uri`` task failed the play when Solr was unreachable. The
    membership test stays the substring check on the response body the role's
    ``when:`` used. The directory request of an iteration lands in the wave
    the same iteration's act closes, so ``cp`` runs after the ``chown``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        probe = (
            f"curl -s http://{plan.connect_host}:{plan.port}/solr/admin/cores"
        )
        result = yield act(Shell, command=probe, name="Check current list of Solr cores", sudo=True)
        if result["exit_status"] != 0:
            raise CommandError(
                host.name, probe, result["exit_status"], result["stderr"]
            )
        content = result["stdout"]
        for core in plan.cores:
            if core in content:
                continue
            yield op(
                files.directory,
                name=f"Ensure Solr conf directories exist ({core})",
                path=f"{plan.home}/data/{core}",
                user=plan.user,
                group=plan.group,
                mode="0755",
                recursive=True,
                sudo=True,
            )
            command = core_command(plan, core)
            created = yield act(
                Shell,
                command=command,
                name=f"Create Solr core {core}",
                sudo=True,
            )
            if created["exit_status"] != 0:
                raise CommandError(
                    host.name, command, created["exit_status"], created["stderr"]
                )

    return deploy


def trim(plan: SolrPlan, fresh_install: bool) -> Deploy:
    """``tasks/trim-fat.yml`` (D10): the workspace tarball and extracted tree
    go only on a host that just installed (the act cannot be a converged
    no-op, and the files are already gone otherwise); the ``solr_remove_cruft``
    trees stay declarative removals that converge on their own facts."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if fresh_install:
            yield act(
                Shell,
                command=f"rm -f {plan.tgz_path} && rm -rf {plan.src_dir}",
                name="Remove the downloaded Solr archive",
                sudo=True,
            )
        if plan.remove_cruft:
            yield op(
                files.file,
                name="Remove Solr docs",
                path=f"{plan.install_path}/docs",
                present=False,
                force=True,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove Solr example dir",
                path=f"{plan.install_path}/example",
                present=False,
                force=True,
                sudo=True,
            )

    return deploy


# --- the role ----------------------------------------------------------------


def solr(v: VarsSet[SolrVars]) -> Deploy:
    """Install and configure Apache Solr on Ubuntu and RedHat hosts, and run its handler.

    Args:
        v: The role's resolved variables, one :class:`SolrVars` per host
            (``resolve_vars(SolrVars, "solr", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        ValueError: ``version`` is not dotted digits, names a major below 5,
            or a required string is empty. Raised by pydantic while the
            variables are resolved, so before any host is contacted.
        CommandError: The install script, the core probe or a core-creation
            chain exited non-zero. Raised in the body from the barrier's own
            ``Result`` -- an ``act`` never raises on a failing exit status, so
            the check belongs to the role (D4, D9); the RHEL stop workaround
            deliberately has none.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in TARGET_FAMILIES:
            return None
        hv = v.for_host(host)

        plan = solr_plan(hv)

        # Wave 0: user.yml, closed by the distribution read the wrapper
        # branch dispatches on (D6).
        if plan.create_user:
            yield from accounts(plan)(host)
        distro = yield fact(LinuxDistribution)

        # Wave 1: install.yml's three package tasks, closed by the D2 gate --
        # the merged stat/creates read that decides the whole install branch.
        yield from packages(DEPENDENCIES, "Ensure dependencies are installed")(host)
        yield from packages(
            wrapper_packages_for(host.family, distro), "Ensure service wrapper is installed"
        )(host)
        installed = yield fact(FileExists, path=plan.installed_check)

        # Wave 2 (fresh hosts only): the tarball, the extraction, and the
        # script act that follows them; the RedHat workaround rides after the
        # script, in task order.
        if not installed:
            yield from fetch(plan)(host)
            yield from run_install_script(plan)(host)

        # Wave 3: the service task (main.yml, before configure.yml) and the
        # configure pair, closed by the handler checkpoint. The checkpoint
        # must immediately follow the stage it reports on.
        if plan.service_manage:
            yield op(
                systemd.service,
                name="Ensure solr is started and enabled on boot",
                service=plan.service_name,
                running=plan.service_state == "started",
                enabled=True,
                sudo=True,
            )
        yield from configure(plan)(host)
        wave_report = yield checkpoint("configure done")

        # Wave 4: the restart on the notified hosts (D8 flushes it here,
        # before the core loop addresses the server), then cores.yml, then
        # trim-fat.yml.
        notified = changed_hosts(wave_report, NOTIFY_RESTART)
        if plan.restart_handler_enabled:
            yield from restart_handler(notified, plan.service_name, sleep=HANDLER_SLEEP)(host)
        if plan.cores:
            yield from create_cores(plan)(host)
        yield from trim(plan, fresh_install=not installed)(host)

        return None

    return deploy


__all__ = [
    "SolrVars",
    "solr",
]
