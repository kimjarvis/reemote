# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The backup role (migrated from ``geerlingguy.backup``).
#
# Installs the Rsync-and-Cron backup scheme on Ubuntu and RedHat-family hosts:
# the backup directory, the rendered ``backup.sh`` script and its
# ``backup-exclude.txt``, the cron entry that runs them, and -- when both host
# key halves are supplied -- the backup server's key in the system-wide
# ``/etc/ssh/ssh_known_hosts``. :func:`backup` is the whole task list and
# :class:`BackupVars` is ``defaults/main.yml``, bound from the inventory entry's
# ``backup`` role mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family -- the two the
# upstream CI matrix runs (``rockylinux9``/``ubuntu2204``). The role itself
# carries **no** family dispatch at all: no ``vars/<OS>.yml``, no
# ``setup-<Family>.yml`` and no package task (the README lists ``rsync`` and
# ``cron`` as external requirements), so both families emit the identical
# stream. A host outside both families (e.g. Alpine) returns before its first
# ``yield`` and emits no requests, no barriers and no log lines at all.
#
# The stream is one deploy body of plain requests -- no ``fact``/``act`` gate,
# no checkpoint and no handler, because the role ships no ``handlers/main.yml``
# and reads nothing between its tasks. The whole role is therefore **one wave**
# on every host, fresh or converged: five requests (the directory, the two
# templates and their two attribute companions), the cron entry, and a sixth
# when the host key is configured. A converged host re-runs the same wave and
# reports no change anywhere.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the play-level ``become`` becomes an explicit ``sudo=True`` on every
#   file request; the cron request elevates only when ``backup_user`` is
#   ``root`` (D5). The role owns no package task, so nothing is installed
#   beyond the four file/cron changes upstream makes.
# * D2: ``backup_user``'s ``{{ ansible_env.SUDO_USER | default(ansible_env.USER,
#   true) | default(ansible_user_id, true) }}`` chain collapses onto inventory
#   data -- reemote gathers no ``ansible_env``. ``SUDO_USER`` names the user who
#   invoked sudo, i.e. the connecting user, and ``ansible_user_id`` is the same
#   person when the play runs unprivileged: both answer
#   ``connection.username``, and an explicit ``backup_user`` still wins.
# * D3: the two templates render control-side as plain f-strings -- no Jinja2,
#   so no ``reemote[templates]`` extra (the ``php``/``certbot`` shape). Every
#   byte matches Ansible's render of the default variables except the
#   ``{{ ansible_managed }}`` line, which states the real provenance. The
#   ``{% if backup_mysql %}`` block is absent because that branch is scoped out
#   (D7), and the ``{% for directory %}`` loop is the plan's tuple.
# * D4: Ansible's ``template`` reports a change when only the mode or owner
#   drifts; :func:`~reemote.modules.files.install` compares content alone. Each
#   install is therefore paired with a :func:`~reemote.modules.files.file`
#   attribute request (the elasticsearch-curator precedent), which is where the
#   upstream task's owner/group/mode enforcement actually lives.
# * D5: the cron task's ``user=`` becomes a privilege mapping
#   (:func:`cron_privilege`): the upstream default (the connecting user) targets
#   the unprivileged request's table, ``root`` targets ``sudo=True``, and any
#   third user raises -- ``crontab.crontab`` deliberately has no ``user``
#   parameter (issue #46).
# * D6: ``state: "{{ backup_cron_job_state }}"`` becomes ``present=``; a value
#   outside ``present``/``absent`` raises at variable resolution, exactly where
#   Ansible's ``cron`` module rejects it.
# * D7: the MySQL branch -- ``include_tasks: databases.yml`` and the template's
#   dump block -- is **rejected** at variable resolution. The Phase 0 scope
#   covers the default path (``backup_mysql: false``), and the branch has no
#   faithful mapping anyway: :func:`~reemote.modules.mysql.user` deliberately
#   drops Ansible's ``password`` option, and the role's ``mysql_user`` task is
#   built around one. ``backup_mysql_user``/``backup_mysql_password``/
#   ``backup_mysql_credential_file`` are not modelled at all.
# * D8: reemote ships no ``known_hosts`` primitive (the same boundary
#   ``git.repo`` documents), so the host-key task maps onto a pure line edit of
#   ``/etc/ssh/ssh_known_hosts``: the host's line is replaced in place when a
#   line already starts with that name, appended otherwise, and a verbatim
#   match is the fixpoint that converges. There is no ``hash_address`` support
#   (a hashed entry is not matched, so it is added beside it), no merging of
#   several keys onto one line, no removal, and the created file is ``0644``
#   root-owned while an existing file's ownership is left alone -- upstream
#   enforces no attributes on this path either.
# * D9: the derived defaults are computed at plan time from the resolved
#   ``backup_user``: an empty :attr:`BackupVars.path` means
#   ``/home/<user>/backups`` and an empty :attr:`BackupVars.directories` the
#   upstream pair, so overriding one variable still moves the others, as
#   Ansible's ``{{ backup_user }}`` interpolation did.
# """

from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ..core import op
from ..hosts import Host
from ..modules import crontab, files
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem

# --- role constants (defaults/main.yml, frozen for both target families) ------

#: The families the upstream CI matrix runs. Neither is branched on -- they are
#: the guard's whole content (deviation D2's family-agnostic task list).
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``backup_cron_job_state``'s legal values, i.e. Ansible ``cron``'s ``state``.
CRON_STATES = ("present", "absent")

#: ``backup_directories``' two upstream entries, as names under ``/home/<user>``.
DEFAULT_DIRECTORY_NAMES = ("domains", "repositories")

#: The rendered script's file name (``Copy backup script to server.``).
SCRIPT_FILE = "backup.sh"

#: The rsync excludes file's name (``Copy excludes file to server.``).
EXCLUDE_FILE = "backup-exclude.txt"

#: The ``{{ ansible_managed }}`` line's replacement (deviation D3).
MANAGED_HEADER = "Managed by reemote (migrated from geerlingguy.backup)"

#: The upstream task's cron entry name, kept verbatim; ``crontab.crontab``
#: stores it as a ``# reemote-name=`` marker comment.
CRON_NAME = "Backup cron job"

#: The system-wide known-hosts file the host-key task edits (deviation D8).
KNOWN_HOSTS_PATH = "/etc/ssh/ssh_known_hosts"

# The three modes the upstream tasks state, as the tasks enforce them on every
# run (D4 is about *detecting* that enforcement, not about the values).
DIRECTORY_MODE = "0775"
SCRIPT_MODE = "0744"
EXCLUDE_MODE = "0644"
KNOWN_HOSTS_MODE = "0644"

# The request names are the upstream task names verbatim -- they are what a
# report line reads as, and the migration's task-by-task claim rests on it.
DIRECTORY_NAME = "Ensure backup folder exists."
SCRIPT_NAME = "Copy backup script to server."
SCRIPT_ATTRS_NAME = f"Set {SCRIPT_FILE} attributes."
EXCLUDE_NAME = "Copy excludes file to server."
EXCLUDE_ATTRS_NAME = f"Set {EXCLUDE_FILE} attributes."
CRON_TASK_NAME = "Configure backup cron job."
KNOWN_HOSTS_NAME = "Add backup remote host key to server."


# --- variables ---------------------------------------------------------------


class BackupVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``backup`` role mapping, so ``backup_hour`` there sets
    :attr:`hour`. The model is frozen, so it stays hashable through the deploy
    body (a :class:`~reemote.rolevars.VarsSet` is closed over by the factory),
    and sequences are tuples, never lists.

    The three derived defaults are *empty* here: :attr:`user` falls back to the
    inventory login user, :attr:`path` to ``/home/<user>/backups`` and
    :attr:`directories` to the upstream pair (deviation D9). The MySQL knobs
    other than the gate (:attr:`mysql`) are deliberately **absent** -- the
    branch is scoped out (deviation D7), and ``extra="forbid"`` rejects any
    attempt to set them.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``backup_cron_job_state``: ``"present"`` or ``"absent"``, the cron
    #: entry's ``state=`` (deviation D6).
    cron_job_state: str = "present"
    #: ``backup_hour``: the cron hour, a string exactly as upstream quotes it.
    hour: str = "3"
    #: ``backup_minute``: the cron minute (``"00"``, not ``0``).
    minute: str = "00"
    #: ``backup_user``: empty means the inventory login user (deviation D2).
    user: str = ""
    #: ``backup_path``: empty means ``/home/<user>/backups`` (deviation D9).
    path: str = ""
    #: ``backup_directories``: empty means the upstream pair under the user's
    #: home; a list is accepted and frozen as a tuple.
    directories: tuple[str, ...] = ()
    #: ``backup_exclude_items``: one line each in ``backup-exclude.txt``.
    exclude_items: tuple[str, ...] = (".DS_Store", "cache", "tmp")
    #: ``backup_identifier``: the directory named for this server on the
    #: backup host. Upstream's placeholder default is kept.
    identifier: str = "id_here"
    #: ``backup_remote_connection``: the ``rsync`` destination's ``user@host``.
    remote_connection: str = "user@backup.example.com"
    #: ``backup_remote_base_path``: where the backups live on that host.
    remote_base_path: str = "~/backups"
    #: ``backup_remote_connection_ssh_options``: spliced into the script's
    #: ``-e 'ssh <here>'``, so an empty value leaves the trailing space the
    #: Jinja render produced.
    remote_connection_ssh_options: str = ""
    #: ``backup_remote_host_name``: the host-key task's first gate; empty (the
    #: upstream default) means the task is skipped.
    remote_host_name: str = ""
    #: ``backup_remote_host_key``: the second gate; name and key must both be
    #: set, as upstream's two ``when:`` clauses required.
    remote_host_key: str = ""
    #: ``backup_mysql``: only ``false`` is migrated -- ``true`` raises at
    #: resolution (deviation D7, the Phase 0 scope).
    mysql: bool = False

    @field_validator("directories", mode="before")
    @classmethod
    def _normalize_directories(cls, value: Any) -> Any:
        """A YAML list arrives as a list; freeze it as a tuple."""
        if isinstance(value, (list, tuple)):
            return tuple(value)
        return value

    @field_validator("exclude_items", mode="before")
    @classmethod
    def _normalize_excludes(cls, value: Any) -> Any:
        """Same for ``backup_exclude_items``."""
        if isinstance(value, (list, tuple)):
            return tuple(value)
        return value

    @model_validator(mode="after")
    def _reject_scoped_out(self) -> "BackupVars":
        """Fail fast, before any host is contacted, on the two values Ansible
        would have rejected or that this migration does not carry: a cron
        ``state`` outside ``present``/``absent`` (D6) and the MySQL branch
        (D7)."""
        if self.cron_job_state not in CRON_STATES:
            raise ValueError(
                "backup_cron_job_state must be 'present' or 'absent', got "
                f"{self.cron_job_state!r}"
            )
        if self.mysql:
            raise ValueError(
                "backup_mysql is scoped out of this migration: the branch's "
                "mysql_user task is built around a password, and "
                "reemote.modules.mysql.user deliberately has no password "
                "option (deviation D7)"
            )
        return self


# --- pure helpers ------------------------------------------------------------


def login_user(host: Host) -> str:
    """The inventory login name -- what ``ansible_env.SUDO_USER`` answers.

    ``connection.username`` (or its ``user`` alias) is the user the deploy
    connects as, and the sudo *invoker*, which is precisely the variable the
    upstream role's ``backup_user`` default chain prefers (deviation D2). An
    entry with neither key answers ``""``, which :func:`backup_plan` turns into
    a raised error rather than a relative path.
    """
    connection = host.connection or {}
    return connection.get("username") or connection.get("user") or ""


def cron_privilege(user: str, login: str) -> bool:
    """Map ``backup_user`` onto the cron request's privilege (deviation D5).

    ``crontab.crontab`` edits the *invoking* user's table -- which table
    follows the request's privilege, never a ``user=`` argument. The upstream
    default (the connecting user) is the unprivileged request, ``root`` is
    ``sudo=True``; a third user cannot be targeted and raises.
    """
    if user == "root":
        return True
    if user == login:
        return False
    raise ValueError(
        f"backup_user {user!r} names a third user's crontab, which this "
        "migration cannot target: crontab.crontab follows the request's "
        "privilege, never a user= argument. Use the login user or 'root' "
        "(and create that account before running the role)"
    )


def known_hosts_transform(name: str, key: str) -> Callable[[str | None], str]:
    """Ansible's ``known_hosts`` module as a pure line edit (deviation D8).

    The returned callable takes the file's current text (``None`` when the
    file does not exist) and answers the desired text: one line per host
    name, replaced in place when a line already starts with *name*, appended
    otherwise. An exact match is returned unchanged, which is the fixpoint
    that lets a converged host report no change.
    """
    entry = f"{name} {key}"

    def transform(current: str | None) -> str:
        if current is None:
            return f"{entry}\n"
        lines = current.splitlines()
        for index, line in enumerate(lines):
            if line.split(" ", 1)[0] != name:
                continue
            if line == entry:
                return current
            lines[index] = entry
            break
        else:
            lines.append(entry)
        return "\n".join(lines) + "\n"

    return transform


# --- the render of the two templates -----------------------------------------


@dataclass(frozen=True)
class BackupPlan:
    """One host's resolved targets: the derived defaults and both renders.

    Built by :func:`backup_plan` from the host's variables and its inventory
    login user, so every request downstream reads a plain attribute -- the
    pure half of the role, and what the offline test compares against.
    """

    #: ``backup_user``, resolved (never empty -- D2 raises instead).
    user: str
    #: ``backup_path``, resolved (D9).
    path: str
    #: ``backup_directories``, resolved (D9).
    directories: tuple[str, ...]
    #: ``backup_exclude_items``, verbatim.
    exclude_items: tuple[str, ...]
    #: ``backup_identifier``.
    identifier: str
    #: ``backup_remote_connection``.
    remote_connection: str
    #: ``backup_remote_base_path``.
    remote_base_path: str
    #: ``backup_remote_connection_ssh_options``.
    ssh_options: str
    #: ``backup_minute``.
    minute: str
    #: ``backup_hour``.
    hour: str
    #: ``backup_cron_job_state == "present"`` (deviation D6).
    cron_present: bool
    #: The cron request's ``sudo`` (deviation D5).
    cron_sudo: bool
    #: ``backup_remote_host_name``.
    host_name: str
    #: ``backup_remote_host_key``.
    host_key: str

    @property
    def script_path(self) -> str:
        """``{{ backup_path }}/backup.sh``, the script task's ``dest:``."""
        return f"{self.path}/{SCRIPT_FILE}"

    @property
    def exclude_path(self) -> str:
        """``{{ backup_path }}/backup-exclude.txt``."""
        return f"{self.path}/{EXCLUDE_FILE}"

    @property
    def job(self) -> str:
        """The cron ``job:`` -- the script's own path."""
        return self.script_path

    @property
    def host_key_entry(self) -> str:
        """The ``known_hosts`` ``key:`` value: ``<name> <key>``."""
        return f"{self.host_name} {self.host_key}"


def render_backup_script(plan: BackupPlan) -> str:
    """``templates/backup.sh.j2``, rendered control-side (deviation D3).

    The header block, the two common variables, and one ``rsync`` line per
    directory in the plan's order, then the blank line the template leaves
    after ``{% endfor %}``. Byte-identical to Ansible's render of the same
    variables apart from the ``{{ ansible_managed }}` line; the MySQL dump
    block is not emitted, because that branch is scoped out (deviation D7).
    """
    lines = [
        "#!/bin/bash",
        "#",
        f"# {MANAGED_HEADER}",
        "#",
        "# Backup for simple servers - shell script.",
        "#",
        "# @author Jeff Geerling, 2014, 2017",
        "",
        "# Common variables.",
        f'REMOTE="{plan.remote_connection}"',
        "RSYNC=/usr/bin/rsync",
        "",
        "# Backup individual directories.",
    ]
    lines.extend(
        f"$RSYNC -aqz -e 'ssh {plan.ssh_options}' --delete "
        f"--exclude-from '{plan.exclude_path}' {directory} "
        f"$REMOTE:{plan.remote_base_path}/{plan.identifier}"
        for directory in plan.directories
    )
    # The template's trailing blank line survives ``trim_blocks``, so the
    # script ends with the last rsync line, a newline, and an empty line.
    lines.append("")
    return "\n".join(lines) + "\n"


def render_exclude_file(plan: BackupPlan) -> str:
    """``templates/backup-exclude.txt.j2``: the header plus one item a line."""
    lines = [f"# {MANAGED_HEADER}", *plan.exclude_items]
    return "\n".join(lines) + "\n"


def backup_plan(hv: BackupVars, host: Host) -> BackupPlan:
    """``defaults/main.yml``'s interpolation chain, resolved for one host.

    ``backup_user`` falls back to the inventory login user (D2), ``backup_path``
    and ``backup_directories`` to shapes built from the *resolved* user (D9),
    and the cron request's privilege is derived from the same pair, so an
    unusable user raises here -- in the body's opening lines, before the first
    request is yielded and therefore before anything is applied.
    """
    login = login_user(host)
    user = hv.user or login
    if not user:
        raise ValueError(
            f"cannot derive backup_user for {host.name}: the inventory entry "
            "carries no connection username and backup_user is empty -- set "
            "backup_user (or the entry's connection.username) explicitly"
        )
    path = hv.path or f"/home/{user}/backups"
    directories = hv.directories or tuple(
        f"/home/{user}/{name}" for name in DEFAULT_DIRECTORY_NAMES
    )
    return BackupPlan(
        user=user,
        path=path,
        directories=directories,
        exclude_items=hv.exclude_items,
        identifier=hv.identifier,
        remote_connection=hv.remote_connection,
        remote_base_path=hv.remote_base_path,
        ssh_options=hv.remote_connection_ssh_options,
        minute=hv.minute,
        hour=hv.hour,
        cron_present=hv.cron_job_state == "present",
        cron_sudo=cron_privilege(user, login),
        host_name=hv.remote_host_name,
        host_key=hv.remote_host_key,
    )


# --- the sub-deploys (tasks/main.yml, in order) ------------------------------


def ensure(plan: BackupPlan) -> Deploy:
    """The directory and the two templates, with their attribute companions.

    The upstream order: ``Ensure backup folder exists.``, then the script, then
    the excludes file. Each template task enforces owner/group/mode as well as
    content, which is why every :func:`~reemote.modules.files.install` is
    followed by its :func:`~reemote.modules.files.file` companion (D4). All
    four elevate: ``backup_path`` is somebody's home directory (often not the
    sudo user's) and the owner is a named user, which only root can set (D1).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.directory,
            name=DIRECTORY_NAME,
            path=plan.path,
            user=plan.user,
            group=plan.user,
            mode=DIRECTORY_MODE,
            sudo=True,
        )
        yield op(
            files.install,
            name=SCRIPT_NAME,
            content=render_backup_script(plan),
            dest=plan.script_path,
            mode=SCRIPT_MODE,
            user=plan.user,
            group=plan.user,
            sudo=True,
        )
        yield op(
            files.file,
            name=SCRIPT_ATTRS_NAME,
            path=plan.script_path,
            mode=SCRIPT_MODE,
            user=plan.user,
            group=plan.user,
            sudo=True,
        )
        yield op(
            files.install,
            name=EXCLUDE_NAME,
            content=render_exclude_file(plan),
            dest=plan.exclude_path,
            mode=EXCLUDE_MODE,
            user=plan.user,
            group=plan.user,
            sudo=True,
        )
        yield op(
            files.file,
            name=EXCLUDE_ATTRS_NAME,
            path=plan.exclude_path,
            mode=EXCLUDE_MODE,
            user=plan.user,
            group=plan.user,
            sudo=True,
        )

    return deploy


def schedule(plan: BackupPlan) -> Deploy:
    """``Configure backup cron job.`` -- one named entry in the right table.

    ``cron_name`` is the upstream ``name:``, which is the entry's identity:
    changing ``backup_hour`` later edits the same entry instead of adding a
    second one, and ``backup_cron_job_state: absent`` removes it (D6).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            crontab.crontab,
            name=CRON_TASK_NAME,
            command=plan.job,
            cron_name=CRON_NAME,
            minute=plan.minute,
            hour=plan.hour,
            present=plan.cron_present,
            sudo=plan.cron_sudo,
        )

    return deploy


def trust(plan: BackupPlan) -> Deploy:
    """``Add backup remote host key to server.``, behind the role's two gates.

    Upstream runs it only when ``backup_remote_host_name`` **and**
    ``backup_remote_host_key`` are non-empty; setting exactly one is the
    upstream no-op, so nothing is emitted -- not an error. The edit itself is
    deviation D8.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if not plan.host_name or not plan.host_key:
            return None
        yield op(
            files.transform,
            name=KNOWN_HOSTS_NAME,
            path=KNOWN_HOSTS_PATH,
            transform=known_hosts_transform(plan.host_name, plan.host_key),
            mode=KNOWN_HOSTS_MODE,
            sudo=True,
        )
        return None

    return deploy


# --- the role ----------------------------------------------------------------


def backup(v: VarsSet[BackupVars]) -> Deploy:
    """Install the backup directory, script, excludes file and cron entry.

    Covers both families the upstream CI runs. There is nothing to branch on:
    the role ships no per-family variables, no setup include and no package
    task, so an Ubuntu and a RedHat host get the same wave of the same
    requests, and the only per-host variation is the login user the derived
    defaults interpolate (D2) and the cron table its identity selects (D5).

    Args:
        v: The role's resolved variables, one :class:`BackupVars` per host
            (``resolve_vars(BackupVars, "backup", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return; a composing role sequences it
        with ``yield from scoped("backup", backup(v))(host)``.

    Raises:
        ValueError: A role variable is invalid (raised by pydantic while the
            variables are resolved: a cron ``state`` that is neither
            ``present`` nor ``absent``, or ``backup_mysql`` turned on), or
            :func:`backup_plan` cannot derive a usable ``backup_user`` for the
            host -- raised in the body's opening lines, before any request is
            applied.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return None
        plan = backup_plan(hv, host)
        yield from ensure(plan)(host)
        yield from schedule(plan)(host)
        yield from trust(plan)(host)
        return None

    return deploy


__all__ = [
    "BackupVars",
    "backup",
]
