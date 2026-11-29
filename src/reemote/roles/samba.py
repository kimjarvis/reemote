# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Samba role (migrated from ``geerlingguy.ansible-role-samba``).
#
# Installs the Samba server packages on Ubuntu and RedHat hosts and starts plus
# enables the family's SMB daemon -- ``smbd`` on Debian/Ubuntu, ``smb`` on
# RHEL/CentOS/Fedora. :func:`samba` is the whole task list,
# :class:`SambaVars` is the one variable ``include_vars`` brings in, and
# :func:`~reemote.rolevars.resolve_vars` binds it from the inventory entry's
# ``samba`` role mapping.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- the two of
# the three requested families that the Ansible role supports. ``vars/`` ships
# ``Debian.yml``, ``RedHat.yml`` and ``Suse.yml``, the three install tasks guard
# on ``ansible_facts.os_family`` being ``Debian``, ``RedHat`` or ``Suse``, and
# the CI matrix tests ubuntu2404 and rockylinux10. Alpine has no upstream path
# at all: no ``vars/Alpine.yml`` for the ``include_vars`` dispatch to load and no
# ``when:`` that matches, so the role would die on the unguarded service task's
# undefined ``samba_daemon``. An off-target host therefore returns before its
# first ``yield`` and emits no requests, no barriers and no log lines -- parity,
# not scope.
#
# The stream is **one wave and no barriers** -- the simplest shape in the corpus
# alongside ``git`` and ``nodejs``:
#
# 0. :func:`install` and :func:`start_service` -- the family's package install,
#    then the started-and-enabled unit. Nothing is read back: the package lists
#    and the daemon name are frozen per family, so there is no ``fact`` to fetch
#    and no ``LinuxDistribution`` barrier (the vars split by OS family only, not
#    by release, and the inventory declares the family up front).
#
# **No checkpoint either.** A checkpoint exists to read a wave's notifications
# for a handler, and this role has no live handler: ``handlers/main.yml`` ships
# ``restart smb`` but no task notifies it (D3). Emitting a barrier that could
# only ever report "0 hosts notified" would be a speculative add, so the wave
# closes with the deploy itself, exactly as Ansible's play-end flush runs nobody.
#
# Deviations from the Ansible role, all deliberate:
#
# * ``include_vars`` and the two ``when:`` guards become the body's opening
#   family check plus one ``host.family`` branch (D1), with the upstream task
#   names verbatim, periods included.
# * the ``Suse`` install task and ``vars/Suse.yml`` are scoped out (D2):
#   reemote's inventory ``family`` is the closed set ``RedHat``/``Ubuntu``/
#   ``Alpine``, so no Suse host can be declared, and the corpus ships no zypper
#   modules. ``meta/main.yml`` does list SLES and openSUSE -- this role cannot
#   run there yet, which is a library boundary rather than a migration gap.
# * ``restart smb`` is dead code upstream -- no task carries ``notify:`` and none
#   uses ``listen:``, so Ansible never runs it -- and it is deliberately absent
#   here too (D3), the nginx dead-handler precedent. Nothing about the package
#   install restarts a running daemon in either implementation.
# * ``samba_daemon`` has no ``defaults/main.yml`` entry at all -- the README
#   says "Role Variables: None" -- so :attr:`SambaVars.daemon` defaults to
#   ``None``, meaning "not defined", and the body substitutes the family's
#   :data:`DAEMONS` table (D4). An explicit key wins over the table exactly as
#   ``-e samba_daemon=…`` (extra-vars precedence) won over ``include_vars``.
# * there is no apt cache refresh (D5): the role has none. The
#   ``apt: update_cache=yes`` task lives in ``molecule/default/converge.yml`` as
#   a ``pre_task``, which is test scaffolding rather than role behaviour -- the
#   sibling memcached role, by contrast, carries its refresh in ``tasks/main.yml``
#   and reproduces it.
# * the implicit variable assumptions become :class:`SambaVars` validation (D6):
#   an empty daemon name is a pydantic rejection at
#   :func:`~reemote.rolevars.resolve_vars` time, before any host is contacted.
# """

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..hosts import Host
from ..modules import apt, dnf, systemd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem

# --- role constants (tasks/main.yml + vars/<OS>.yml, both target families) ----

#: The families the role runs on -- the two requested families the Ansible role
#: supports. Anything else (``"Alpine"``) returns before its first ``yield`` and
#: emits no requests, no barriers and no log lines at all.
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")

#: ``tasks/main.yml``'s Debian-family ``apt`` list, verbatim and in order: the
#: server plus its common configuration package. Unlike the RedHat and Suse
#: tasks, upstream names the ``apt`` module directly here, which is why the
#: Ubuntu half maps to :func:`~reemote.modules.apt.apt.packages`.
DEBIAN_PACKAGES: tuple[str, ...] = ("samba", "samba-common")

#: ``tasks/main.yml``'s RedHat-family ``package`` list, verbatim and in order:
#: the server, the client tools, the common package and the CIFS mount helper.
#: The generic ``package`` module resolves to ``dnf`` on this family.
REDHAT_PACKAGES: tuple[str, ...] = ("samba", "samba-client", "samba-common", "cifs-utils")

#: ``vars/Debian.yml``'s and ``vars/RedHat.yml``'s ``samba_daemon``, frozen per
#: family: the unit the service task starts and enables. ``vars/Suse.yml`` shares
#: the RedHat spelling but is out of scope (D2).
DAEMONS: dict[str, str] = {
    "Ubuntu": "smbd",
    "RedHat": "smb",
}

#: The Debian install task's name, verbatim -- including the trailing period,
#: which is what a log entry and any future notification are keyed by.
INSTALL_DEBIAN = "Ensure Samba-related packages are installed (Debian)."

#: The RedHat install task's name, verbatim. The Suse task's ``(Suse).``
#: sibling is scoped out (D2).
INSTALL_REDHAT = "Ensure Samba-related packages are installed (RedHat)."

#: The service task's name, verbatim. It is unguarded upstream -- it runs on
#: every family that survived ``include_vars`` -- and is the role's last task.
SERVICE_TASK = "Ensure Samba is running and set to start on boot."


# --- variables ---------------------------------------------------------------


class SambaVars(BaseModel):
    """The role's static inputs, unprefixed.

    ``geerlingguy.samba`` documents no role variables at all ("Role Variables:
    ``None``"): ``samba_daemon`` arrives through ``include_vars`` from
    ``vars/<OS>.yml``. :attr:`daemon` is that variable, so ``None`` means "not
    defined" and the family's :data:`DAEMONS` entry applies (D4), while an
    explicit key in the inventory's ``samba`` mapping overrides it -- the same
    precedence ``-e samba_daemon=…`` had.

    The model is frozen and hashable, so every sequence is a ``tuple`` and a
    value that reaches :func:`~reemote.core.op` hashes (design doc section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``samba_daemon``: the systemd unit to start and enable. ``None`` means
    #: "not defined" -- the family's ``vars/<OS>.yml`` value applies (D4).
    daemon: str | None = None

    @field_validator("daemon")
    @classmethod
    def _daemon_non_empty(cls, value: str | None) -> str | None:
        """An empty unit name is a typo, not "unset"."""
        if value is not None and not value:
            raise ValueError("must be a non-empty string or null")
        return value


# --- pure helpers ------------------------------------------------------------


def samba_packages(family: str) -> tuple[str, ...]:
    """The family's install list, straight out of ``tasks/main.yml``.

    ``include_vars`` picked the file; the ``when:`` chose the task. Both collapse
    into this lookup keyed by the inventory's declared ``family`` (D1), so an
    unsupported family never reaches it -- the guard returns first.
    """
    return REDHAT_PACKAGES if family == "RedHat" else DEBIAN_PACKAGES


def samba_daemon(hv: SambaVars, family: str) -> str:
    """The resolved unit name: the variable if set, else the family's default.

    Reproduces ``include_vars`` plus the ``-e`` override precedence in one
    table lookup (D4) -- no ``LinuxDistribution`` read, since the split is by OS
    family only and the family is already known.
    """
    return hv.daemon if hv.daemon is not None else DAEMONS[family]


# --- the deploy stages --------------------------------------------------------


def install(family: str) -> Deploy:
    """``tasks/main.yml``'s package task -- ``apt`` on Ubuntu, ``package`` on RedHat.

    One request either way, under the upstream task name for that family, so a
    log reads like the Ansible output. The lists are frozen verbatim (D1), the
    state is the modules' default "present", and nothing notifies: neither
    install task carries ``notify:`` upstream, which is why the role needs no
    notification set at all (D3). There is no cache refresh ahead of it --
    ``update_cache`` lives in the molecule ``pre_tasks``, not in the role (D5).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        packages_op = dnf.packages if family == "RedHat" else apt.packages
        yield op(
            packages_op,
            name=INSTALL_REDHAT if family == "RedHat" else INSTALL_DEBIAN,
            packages=samba_packages(family),
            sudo=True,
        )

    return deploy


def start_service(daemon: str) -> Deploy:
    """The role's last task: ``service: state=started enabled=yes``.

    Both flags are fact-gated inside :func:`~reemote.modules.systemd.systemd.service`
    (the unit's active state and its enablement symlink), so a running, enabled
    daemon yields no commands and the converged host is quiet. The unit is the
    family's :data:`DAEMONS` entry unless the variable overrode it (D4); it is
    managed as named, so ``smbd`` on Ubuntu and ``smb`` on RedHat are the
    packaged units, and no ``daemon_reload`` precedes the request -- the role
    writes no unit file.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            systemd.service,
            name=SERVICE_TASK,
            service=daemon,
            running=True,
            enabled=True,
            sudo=True,
        )

    return deploy


# --- the role ----------------------------------------------------------------


def samba(v: VarsSet[SambaVars]) -> Deploy:
    """Install Samba and start plus enable its daemon on Ubuntu and RedHat hosts.

    Args:
        v: The role's resolved variables, one :class:`SambaVars` per host
            (``resolve_vars(SambaVars, "samba", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        ValueError: A role variable is invalid -- an empty
            :attr:`SambaVars.daemon`, or a mapping key that names no field.
            Both are raised by :func:`~reemote.rolevars.resolve_vars` while the
            variables are resolved, before any host is contacted; the deploy
            body itself never raises -- there is no barrier to misread and no
            version to gate on. A host whose declared family has no SMB unit
            installed fails at the service request, which is the same outcome
            the role's unguarded service task produced.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        # The family guard is the body's opening if, not a when= on each
        # request: an off-target host emits no requests and no log lines (D1).
        if host.family not in TARGET_FAMILIES:
            return

        # One wave, no barrier: the package task, then the unguarded service
        # task on the resolved unit. Order is the task list's order, so the
        # unit exists by the time systemctl is asked about it.
        yield from install(host.family)(host)
        yield from start_service(samba_daemon(hv, host.family))(host)

    return deploy


__all__ = [
    "SambaVars",
    "samba",
]
