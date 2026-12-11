# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The journald role (migrated from ``linux-system-roles/journald``).
#
# Configures the systemd-journald service on Ubuntu and RedHat hosts the way the
# role's task list does: the ``systemd`` package, the running and enabled state
# of ``systemd-journald.service`` and ``systemd-journal-flush.service``, the
# ``/etc/systemd/journald.conf.d`` drop-in directory, the persistent or volatile
# journal storage directory with its ``systemd-tmpfiles --create`` application,
# the rendered ``[Journal]`` drop-in itself, and the role's single
# ``Restart journald services`` handler. :func:`systemd_journald` is the whole
# task list, and :class:`JournaldVars` is ``defaults/main.yml`` together with
# the asserts of ``tasks/assert_role_vars.yml``, bound from the inventory
# entry's ``journald`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families. The role
# itself is family-neutral (everything is ``systemd``), and the LSR platform
# matrix covers Fedora, RHEL and its clones alongside Debian and Ubuntu; an
# off-target host returns before its first ``yield``, emitting no requests, no
# barriers and no log lines at all (D1). The role's ostree and
# transactional-update branches are out of scope (D2), and so is its
# ``sr_fingerprint`` telemetry module (D3) -- neither has a reemote counterpart
# to invent one for.
#
# The stream is **three waves on a fresh host, two once converged**:
#
# 0 :func:`install`, :func:`enable_services` and :func:`configure_dirs` -- the
#    package, the two ``systemd.service`` requests, and the two
#    ``files.directory`` requests -- closed by the ``act(Shell,
#    "systemd-tmpfiles --create …")`` barrier, which mirrors the role's
#    ``command:`` task and only makes sense once the directory it prefixes has
#    been created.
# 1 :func:`configure` -- the ``systemd_journald.config`` drop-in request,
#    immediately followed by ``checkpoint("configure done")``. The checkpoint
#    *is* the role's ``notify:`` line: it reads the wave that just closed.
# 2 the handler -- one ``systemd.service(restarted=True)`` per journald unit,
#    only on the hosts the checkpoint found changed. A converged pass notifies
#    nobody, the wave has no records, and it is not appended.
#
# :func:`systemd_journald` returns ``None`` on every path: no composing role
# consumes outputs from this one.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the host-family guard is the body's opening ``if``, not a ``when=`` on
#   every request. The role carries no per-OS task dispatch at all -- its
#   ``vars/main.yml`` freezes to the constants below -- so nothing else about
#   the family matters on the target path.
# * D2: the ostree probe (``stat /run/ostree-booted``, the
#   ``ansible.posix.rhel_rpm_ostree`` package use) and the transactional-update
#   branch (``stat /sbin/transactional-update``, the ``rpm -q --whatprovides``
#   liveness probe, the ``reboot`` task and its fail gate) are scoped out:
#   neither image type exists on the target families.
#   :attr:`JournaldVars.transactional_update_reboot_ok` is carried so an
#   existing inventory still binds, and does nothing.
# * D3: the ``sr_fingerprint`` module (begin/success telemetry into a log
#   file) has no analogue and is dropped; nothing in reemote writes a role-run
#   record.
# * D4: the drop-in is written by :func:`~reemote.modules.systemd_journald.config`,
#   not by a rendered template: the same settings lines the Jinja2 template
#   produces (each one gated the same way), but *sorted* by key and without the
#   template's ``Ansible managed`` / ``system_role:journald`` comment header.
#   systemd reads ``[Journal]`` assignments order- and comment-insensitively.
# * D5: the config operation's own restart is switched off
#   (``restarted=False``): the restart rides the *handler*, so it lands at the
#   end of the run like Ansible's notify-at-play-end flush, and it covers both
#   of the role's services, not just ``systemd-journald.service``.
# * D6: the ``debug:`` warning for ``journald_sync_interval`` in volatile mode
#   is not emitted -- reemote has no warn channel -- but the gate behind it is
#   kept faithfully: ``SyncIntervalSec`` renders only on the persistent branch,
#   exactly like the template, so a volatile run silently ignores it.
# * D7: the role's ``setup``-subset fact gathering and ``include_vars`` dispatch
#   collapse entirely: the family comes from the inventory, every consumed
#   constant is frozen below, and the target path reads no fact at all, so the
#   body carries no ``fact`` barrier.
# """

from collections.abc import Generator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..modules import systemd_journald as journald
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint

# --- role constants (vars/main.yml, frozen for the target families) ----------

#: The families the role runs on. Anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines (D1).
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")

#: ``__journald_packages``: the only package the role manages.
PACKAGES: tuple[str, ...] = ("systemd",)

#: ``__journald_services``: the units the role starts and enables, and the
#: handler restarts, in the role's own order.
SERVICES: tuple[str, ...] = ("systemd-journald.service", "systemd-journal-flush.service")

#: ``__journald_dropin_dir``: the directory the role creates 0755 root:root.
DROPIN_DIR = "/etc/systemd/journald.conf.d"

#: ``__journald_dropin_conf``: the filename of the managed drop-in inside it.
DROPIN_NAME = "99-linux-system-roles-journald.conf"

#: ``__journald_persistent_path`` / ``__journald_volatile_path``: the journal
#: storage directories the role ensures, one per ``journald_persistent`` value.
PERSISTENT_PATH = "/var/log/journal"
VOLATILE_PATH = "/run/log/journal"

#: ``__journald_tmpfiles``: the vendor tmpfiles.d snippet the role applies with
#: ``systemd-tmpfiles --create --prefix=<journal dir>`` after each directory.
TMPFILES_SOURCE = "/usr/lib/tmpfiles.d/systemd.conf"

#: ``mode: '2755'`` and ``group: systemd-journal`` on the journal storage
#: directory (owner ``root``); the drop-in directory is plain ``0755`` root:root.
JOURNAL_DIR_MODE = "2755"
JOURNAL_DIR_GROUP = "systemd-journal"
DROPIN_DIR_MODE = "0755"

#: The one notifying request -- the template task's ``notify`` target.
CONFIGURE_NAME = "Deploy journald configuration drop-in"

#: The request names that queue the restart handler: exactly the drop-in write.
NOTIFYING_NAMES: tuple[str, ...] = (CONFIGURE_NAME,)


# --- variables ---------------------------------------------------------------


class JournaldVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``journald`` role mapping, so ``persistent`` there sets
    :attr:`persistent`. Every Ansible default is carried over. The eight
    ``assert_role_vars.yml`` non-negativity gates are :class:`~pydantic.fields.Field`
    constraints, so a negative value raises ``ValidationError`` (a
    ``ValueError``) while the inventory is resolved, before any host is
    contacted, rather than as a mid-play assert.

    Zero is the role's own sentinel for "render no line": the template wraps
    every size, count and time setting in ``| int != 0`` gates, and
    :func:`dropin_settings` reproduces them exactly.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``journald_persistent``: selects the storage branch (and with it
    #: ``Storage=``, the System*/Runtime* setting names, and which journal
    #: directory is ensured).
    persistent: bool = False
    #: ``journald_max_disk_size`` (MiB) -> ``SystemMaxUse``/``RuntimeMaxUse``.
    max_disk_size: int = Field(default=0, ge=0)
    #: ``journald_max_files`` -> ``SystemMaxFiles``/``RuntimeMaxFiles``.
    max_files: int = Field(default=0, ge=0)
    #: ``journald_max_file_size`` (MiB) -> ``SystemMaxFileSize``/``RuntimeMaxFileSize``.
    max_file_size: int = Field(default=0, ge=0)
    #: ``journald_per_user`` -> ``SplitMode=uid`` (persistent branch only).
    per_user: bool = False
    #: ``journald_compression`` -> ``Compress=yes|no``.
    compression: bool = True
    #: ``journald_sync_interval`` (minutes) -> ``SyncIntervalSec``; rendered on
    #: the persistent branch only, as the template gates it (D6).
    sync_interval: int = Field(default=0, ge=0)
    #: ``journald_forward_to_syslog`` -> ``ForwardToSyslog=yes|no``.
    forward_to_syslog: bool = False
    #: ``journald_rate_limit_interval_sec`` -> ``RateLimitIntervalSec`` (seconds).
    rate_limit_interval_sec: int = Field(default=30, ge=0)
    #: ``journald_rate_limit_burst`` -> ``RateLimitBurst``.
    rate_limit_burst: int = Field(default=10000, ge=0)
    #: ``journald_keep_free`` (MiB) -> ``SystemKeepFree``/``RuntimeKeepFree``.
    keep_free: int = Field(default=0, ge=0)
    #: ``journald_max_retention`` (minutes) -> ``MaxRetentionSec``.
    max_retention: int = Field(default=0, ge=0)
    #: ``journald_transactional_update_reboot_ok``: carried so an existing
    #: inventory still binds, and inert -- the transactional-update branch it
    #: gates is out of scope (D2). The type gate (null-or-boolean) is kept.
    transactional_update_reboot_ok: Literal[True, False] | None = None


# --- pure helpers ------------------------------------------------------------


def journal_dir(hv: JournaldVars) -> str:
    """The journal storage directory for the resolved mode.

    ``__journald_persistent_path`` when ``journald_persistent`` is true,
    ``__journald_volatile_path`` otherwise -- the two ``include_tasks``
    branches of ``tasks/main.yml`` collapsed to their one difference.
    """
    return PERSISTENT_PATH if hv.persistent else VOLATILE_PATH


def tmpfiles_command(hv: JournaldVars) -> str:
    """The ``command:`` the volatile/persistent tasks run after the directory.

    ``systemd-tmpfiles --create --prefix=<journal dir> <vendor snippet>``,
    verbatim from ``tasks/persistent.yml`` / ``tasks/volatile.yml``. The task
    is ``changed_when: false``, so it never notifies; as an ``act`` barrier it
    notifies nothing either (there is no operation record to notify on).
    """
    return f"systemd-tmpfiles --create --prefix={journal_dir(hv)} {TMPFILES_SOURCE}"


def dropin_settings(hv: JournaldVars) -> tuple[tuple[str, str], ...]:
    """``templates/journald.conf.j2`` as a pure function of the variables.

    Every Jinja gate is reproduced with its exact condition: the storage line
    and the ``System*``/``Runtime*`` name swap on :attr:`JournaldVars.persistent`;
    ``SplitMode`` and ``SyncIntervalSec`` render on the persistent branch only
    (the former unconditionally there, the latter only when non-zero); the four
    always-present lines follow the zero-gated sizes. The pairs feed
    :func:`~reemote.modules.systemd_journald.config`, which renders the sorted
    ``[Journal]`` section (D4).
    """
    settings: list[tuple[str, str]] = []
    if hv.persistent:
        settings.append(("Storage", "persistent"))
        if hv.max_disk_size:
            settings.append(("SystemMaxUse", f"{hv.max_disk_size}M"))
        if hv.max_files:
            settings.append(("SystemMaxFiles", str(hv.max_files)))
        if hv.max_file_size:
            settings.append(("SystemMaxFileSize", f"{hv.max_file_size}M"))
        settings.append(("SplitMode", "uid" if hv.per_user else "none"))
        if hv.sync_interval:
            settings.append(("SyncIntervalSec", f"{hv.sync_interval}m"))
        if hv.keep_free:
            settings.append(("SystemKeepFree", f"{hv.keep_free}M"))
    else:
        settings.append(("Storage", "volatile"))
        if hv.max_disk_size:
            settings.append(("RuntimeMaxUse", f"{hv.max_disk_size}M"))
        if hv.max_files:
            settings.append(("RuntimeMaxFiles", str(hv.max_files)))
        if hv.max_file_size:
            settings.append(("RuntimeMaxFileSize", f"{hv.max_file_size}M"))
        if hv.keep_free:
            settings.append(("RuntimeKeepFree", f"{hv.keep_free}M"))
    settings.append(("Compress", "yes" if hv.compression else "no"))
    settings.append(("ForwardToSyslog", "yes" if hv.forward_to_syslog else "no"))
    settings.append(("RateLimitIntervalSec", f"{hv.rate_limit_interval_sec}s"))
    settings.append(("RateLimitBurst", str(hv.rate_limit_burst)))
    if hv.max_retention:
        settings.append(("MaxRetentionSec", f"{hv.max_retention}m"))
    return tuple(settings)


# --- helper deploys ----------------------------------------------------------


def install(hv: JournaldVars, family: str = "Ubuntu") -> Deploy:
    """``Ensure required packages are installed``: the family's package op.

    The role uses the plain ``package:`` module with ``state: present``; both
    target families ship ``systemd`` already, so the request is a fact-gated
    no-op on a normal host. The ostree ``use:`` override it also renders for
    image-based systems is out of scope (D2). Neither branch notifies.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if family == "RedHat":
            yield op(
                dnf.packages,
                name="Ensure required packages are installed",
                packages=PACKAGES,
                sudo=True,
            )
        else:
            yield op(
                apt.packages,
                name="Ensure required packages are installed",
                packages=PACKAGES,
                sudo=True,
            )

    return deploy


def enable_services() -> Deploy:
    """``Ensure required services are enabled``: the ``{{ item }}`` loop.

    One ``systemd.service`` request per unit in :data:`SERVICES`, started and
    enabled. Both shipped units converge on a normal host: each is *static*
    (pulled in by socket/alias rather than a ``[Install]`` link), which
    :class:`~reemote.modules.systemd.SystemdServiceEnabled` counts as enabled,
    and ``systemd-journal-flush.service`` is ``Type=oneshot`` with
    ``RemainAfterExit=yes``, so its ``ActiveState`` stays ``active``. Neither
    task notifies.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for service in SERVICES:
            yield op(
                systemd.service,
                name=f"Ensure {service} is running and enabled",
                service=service,
                running=True,
                enabled=True,
                sudo=True,
            )

    return deploy


def configure_dirs(hv: JournaldVars) -> Deploy:
    """The drop-in directory task plus the branch's journal-storage task.

    ``Create journald configuration drop-in directory`` (0755 root:root) and
    ``Ensure persistent/volatile log store exists`` (2755 root:systemd-journal,
    the setgid bit the vendor tmpfiles snippet also expects). ``files.directory``
    converges on mode *and* owner, which is what the Ansible ``file:`` task's
    re-run ok-when-unchanged is. Neither request notifies -- the tmpfiles
    application is the barrier that closes this wave, not a request.
    """
    path = journal_dir(hv)
    store = "persistent" if hv.persistent else "volatile"

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.directory,
            name="Create journald configuration drop-in directory",
            path=DROPIN_DIR,
            mode=DROPIN_DIR_MODE,
            user="root",
            group="root",
            sudo=True,
        )
        yield op(
            files.directory,
            name=f"Ensure {store} log store exists",
            path=path,
            mode=JOURNAL_DIR_MODE,
            user="root",
            group=JOURNAL_DIR_GROUP,
            sudo=True,
        )

    return deploy


def configure(hv: JournaldVars) -> Deploy:
    """``Deploy journald configuration drop-in``: the ``template:`` task.

    :func:`~reemote.modules.systemd_journald.config` spool-and-installs the
    rendered ``[Journal]`` section 0644 at
    ``/etc/systemd/journald.conf.d/`` ``DROPIN_NAME``, idempotent on the whole
    file content, with its own journald-only restart switched off so the
    restart rides the handler instead (D5). This is the sole notifying request;
    its name is :data:`CONFIGURE_NAME`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            journald.config,
            name=CONFIGURE_NAME,
            settings=dropin_settings(hv),
            dropin_name=DROPIN_NAME,
            restarted=False,
            sudo=True,
        )

    return deploy


# --- the role ----------------------------------------------------------------


def systemd_journald(v: VarsSet[JournaldVars]) -> Deploy:
    """Configure systemd-journald on Ubuntu and RedHat hosts, and run the handler.

    Args:
        v: The role's resolved variables, one :class:`JournaldVars` per host
            (``resolve_vars(JournaldVars, "journald", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns ``None`` for every
        host it runs, including a host outside the target families.

    Raises:
        ValueError: The ``systemd-tmpfiles --create`` barrier exited non-zero
            (the snippet is missing or the application failed). Raised inside
            the body, after the directory wave applied and before the drop-in
            is built -- mirroring the failed task Ansible would have stopped
            the play on.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            # D1: an off-target host emits no requests, no barriers and no log
            # lines at all -- the old ``when: ansible_os_family`` guards' work.
            return
        family = host.family

        # Wave 0: the package, the two units, the two directories.
        yield from install(hv, family)(host)
        yield from enable_services()(host)
        yield from configure_dirs(hv)(host)

        # The barrier that closes wave 0 and orders the tmpfiles application
        # after the directory it prefixes. A barrier never raises on a non-zero
        # exit -- the Result is data -- so the fail check lives here (D7 of the
        # role's ``command:`` task: its default ``failed_when`` was a play fail).
        result = yield act(
            Shell,
            command=tmpfiles_command(hv),
            name="Apply tmpfiles.d snippet on the log store",
            sudo=True,
        )
        if result["exit_status"] != 0:
            raise ValueError(
                f"{host.name}: systemd-tmpfiles failed "
                f"(exit {result['exit_status']}): {result['stderr'].strip()}"
            )

        # Wave 1: the drop-in, then read its own outcome. The checkpoint must
        # immediately follow the stage it reports on; one placed after the
        # handler wave would read the handler's entries and notify nobody.
        yield from configure(hv)(host)
        wave_report = yield checkpoint("configure done")

        notified = changed_hosts(wave_report, NOTIFYING_NAMES)

        # Wave 2: the handler -- both services restarted, only on the hosts
        # the checkpoint selected. An empty set yields no request, which is the
        # converged no-op Ansible's handler gives for free.
        yield from restart_handler(notified, SERVICES)(host)

    return deploy


__all__ = [
    "JournaldVars",
    "systemd_journald",
]
