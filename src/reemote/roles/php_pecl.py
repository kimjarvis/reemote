# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The PHP PECL role (migrated from ``geerlingguy.php-pecl``).
#
# Installs PECL extensions with the ``pecl`` command already on the machine --
# the two tasks the upstream role has, and nothing else: no config file, no
# service, no handler. :func:`php_pecl` is ``tasks/main.yml`` and
# :class:`PhpPeclVars` is ``defaults/main.yml`` plus the ``php_pecl_package`` the
# ``include_vars`` dispatch set, bound from the inventory entry's ``php_pecl``
# role mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- exactly what
# the upstream role supports. Its dispatch files are ``vars/Ubuntu.yml``,
# ``vars/Debian.yml``, ``vars/RedHat.yml`` and the EOL ``vars/Debian-8.yml``, its
# CI matrix is ``rockylinux9``, ``ubuntu2204`` and ``debian12``, and
# ``meta/main.yml`` names Ubuntu, Debian, Fedora, SLES and the Generic* aliases.
# Alpine has **no upstream path at all** -- ``include_vars`` would look for a
# nonexistent ``Alpine.yml``, the ``package`` task's ``php-pear`` maps to no apk
# package, and the extension task would fail on ``command not found`` -- so it
# stays outside :data:`TARGET_FAMILIES` as parity, not scope: a host outside the
# two families returns before its first ``yield`` and emits no requests, no
# barriers and no log lines at all.
#
# The stream is short, and how short depends on two variables (design doc
# section 5.7):
#
# * the family's package request, only while :attr:`PhpPeclVars.install_pecl` is
#   on -- the default-off branch upstream guarded with ``when:``. It is the
#   stream's only *request*, hence the only log line the role produces.
# * one ``act(Shell)`` barrier per extension, run on every pass. Each barrier
#   closes the wave it sits at the end of, so the wave count grows with the
#   extension list and a host with no extensions closes nothing at all.
#
# There is no ``fact`` barrier: the upstream ``include_vars`` resolved one
# variable, the package name, and every reachable branch of it agrees (D1, D2).
# There is no ``checkpoint`` either -- the role ships no ``handlers/main.yml`` and
# notifies nothing (D4). No template engine is needed either, so this module never
# imports :mod:`reemote.roles._render` and needs no ``reemote[templates]`` extra.
# No outputs dataclass -- nothing in the corpus consumes any -- so the body returns
# ``None`` on every path, guard included.
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the ``include_vars`` ``with_first_found`` chain (``distribution``-
#   ``major``, then ``distribution``, then ``os_family``) collapses to the single
#   :data:`PECL_PACKAGE`: on both target families the first matching file is
#   ``Ubuntu.yml``/``RedHat.yml``, which both say ``php-pear``. The
#   ``Debian-8.yml`` branch's ``php-pecl`` is unreachable on any release this
#   role targets, so it is scoped out rather than translated, and the chain needs
#   no read to answer it.
# * **D2** no ``LinuxDistribution`` barrier. A role that resolved a per-version
#   package name (like :mod:`reemote.roles.php_mysql`) needs the distribution
#   facts to pick it; this one's answer is the same string everywhere, so the
#   barrier would be an action with no consequence and every host would pay a
#   round-trip for it.
# * **D3** the single unconditional ``package:`` module call becomes the family's
#   own manager -- ``apt.packages`` on Ubuntu, ``dnf.packages`` on RedHat -- under
#   the upstream task name ``Ensure pecl is installed (if configured)``, which
#   both branches share so one name covers the request on either family.
# * **D4** the extension task's ``register`` becomes the body's own read, and its
#   notification is nothing at all: the role has no handlers, so unlike
#   :mod:`reemote.roles.logstash` there is no notification set to feed and the
#   acts are simply the tail of the stream.
# * **D5** ``changed_when: pecl_result is succeeded`` is Ansible truthiness on the
#   registered *dict*, and a mapping is always truthy -- the task reported changed
#   on every run, installed or not. An ``act`` records no report entry, so nothing
#   here reports it either: the visible behaviour (the command runs on every pass,
#   converged included) is identical, and only the phantom ``changed`` flag is
#   dropped. Nothing consumed it, because nothing was notified (D4).
# * **D6** ``failed_when`` is the stdout-marker test alone, and Ansible's
#   ``failed_when`` *replaces* the return-code gate: an exit 1 whose output says
#   ``install ok:`` succeeded for the play. The body reproduces exactly that
#   predicate and raises :class:`~reemote.hosts.CommandError` otherwise, carrying
#   the real exit status and stderr -- so a failure names itself instead of being
#   reported as a success.
# * **D7** the extension name is shell-quoted where upstream interpolated it raw
#   into ``shell:``. The pipeline's ``yes ''`` half is byte-identical; quoting only
#   removes a word-splitting hazard for a name the field validator rejects anyway.
# * **D8** ``pecl`` itself must already be on the host. Upstream expresses that
#   with a Galaxy dependency on ``geerlingguy.php``, which reemote cannot install
#   here: :mod:`reemote.roles.php` is Ubuntu-only while this role must run its
#   RedHat branch too (the same conclusion :mod:`reemote.roles.php_mysql` reached).
#   Run that role first, or turn :attr:`PhpPeclVars.install_pecl` on to get the
#   ``php-pear`` package from this role's own first request.
# * **D9** the role's implicit variable assumptions become pydantic validation:
#   :attr:`PhpPeclVars.install_command` must be a single shell line and every
#   :attr:`PhpPeclVars.extensions` entry a non-blank word, so a bad value raises
#   ``ValidationError`` -- a ``ValueError``, which the runner maps -- before any
#   host is contacted rather than in the middle of a wave.
# """

import shlex
from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..actions import Shell
from ..core import op
from ..hosts import CommandError, Host
from ..modules import apt, dnf
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act

# --- role constants (defaults/main.yml + vars/*.yml, target families) ---------

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``php_pecl_package``, the one variable the ``include_vars`` dispatch set:
#: ``vars/Ubuntu.yml``, ``vars/Debian.yml`` and ``vars/RedHat.yml`` all read
#: ``php-pear``, and the EOL ``vars/Debian-8.yml`` spelling is unreachable on
#: either target family (D1).
PECL_PACKAGE = "php-pear"

#: ``defaults/main.yml``'s ``php_pecl_install_pecl`` -- the gate on the role's
#: only request.
DEFAULT_INSTALL_PECL = False

#: ``defaults/main.yml``'s ``php_pecl_install_command``. The README's Ubuntu
#: 14.04 workaround (``"pecl install -Z"``) is an override of this field.
DEFAULT_INSTALL_COMMAND = "pecl install"

#: The upstream task name, verbatim -- the only log entry this role writes.
INSTALL_NAME = "Ensure pecl is installed (if configured)"

#: ``defaults/main.yml``'s empty ``php_pecl_extensions``.
DEFAULT_EXTENSIONS: tuple[str, ...] = ()

#: The two stdout markers upstream's ``failed_when`` accepted, in the order it
#: tested them (D6). ``pecl`` prints ``install ok:`` after a build and
#: ``extension 'redis' already installed`` when there was nothing to do.
SUCCESS_MARKERS = ("already installed", "install ok:")


# --- variables ---------------------------------------------------------------


class PhpPeclVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``php_pecl`` role mapping, so ``install_pecl`` there sets
    :attr:`install_pecl` (Ansible's ``php_pecl_install_pecl``).
    :attr:`package` is the ``php_pecl_package`` the dispatch defined unless the
    operator overrode it, which is what makes a non-``php-pear`` spelling (the
    ``Debian-8`` one, or a distro-specific name) reachable without a table.

    The model is frozen and :attr:`extensions` -- the only value that reaches a
    barrier after pure processing -- yields a ``tuple`` of strings, so every
    request stays hashable (design doc section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Gates the package request; the upstream default is ``false`` (D3).
    install_pecl: bool = DEFAULT_INSTALL_PECL
    #: ``null`` falls back to :data:`PECL_PACKAGE`.
    package: str | None = None
    #: The command the extension pipeline runs, verbatim (D7).
    install_command: str = DEFAULT_INSTALL_COMMAND
    #: Extensions to install, in the ``with_items`` order.
    extensions: tuple[str, ...] = DEFAULT_EXTENSIONS

    @field_validator("install_command")
    @classmethod
    def _single_line(cls, value: str) -> str:
        """A shell line, not a script.

        :func:`pecl_install_command` splices this into a ``sh -c`` body, so an
        empty value or a newline is a mistake rather than a supported spelling
        (D9).
        """
        if not value.strip():
            raise ValueError("php_pecl_install_command must not be empty")
        if "\n" in value or "\r" in value:
            raise ValueError("php_pecl_install_command must be a single shell line")
        return value

    @field_validator("extensions")
    @classmethod
    def _extension_words(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Every entry is one non-blank extension word.

        A name containing whitespace would be quoted rather than split (D7), so
        it is refused outright -- the extension name space is ``redis``,
        ``xdebug``, ``apcu`` and their peers.
        """
        for extension in value:
            if not extension.strip() or any(char.isspace() for char in extension):
                raise ValueError(
                    f"php_pecl_extensions entry must be one word: {extension!r}"
                )
        return value


# --- pure helpers ------------------------------------------------------------


def pecl_install_command(hv: PhpPeclVars, extension: str) -> str:
    """``sh -c "yes '' | pecl install <extension>"``, the upstream ``shell:`` line.

    ``pecl`` prompts for each optional feature of a package, so the answer to
    every one of them is an empty line -- which is what ``yes ''`` feeds it. The
    command text carries the whole pipeline because
    :class:`~reemote.actions.Shell` sends it verbatim to a shell, and the ``|``
    needs one.

    The ``install_command`` half is spliced as configured -- including the
    README's ``"pecl install -Z"`` workaround for an EOL Ubuntu -- while the
    extension name is quoted, since it is the one part that came from a list
    (D7).
    """
    inner = f"yes '' | {hv.install_command} {shlex.quote(extension)}"
    return f"sh -c {shlex.quote(inner)}"


def extension_install_name(extension: str) -> str:
    """The barrier label for one extension's install act.

    Upstream had a single task looping over the list; one barrier per item needs
    one name per item to keep the transcript readable, so the task name carries
    the item it ran (the ``logstash`` per-plugin precedent).
    """
    return f"Install PECL libaries ({extension})"


def pecl_succeeded(stdout: str) -> bool:
    """Ansible's ``failed_when`` predicate, inverted (D6).

    The play called the run a success when either marker appeared anywhere in
    the registered stdout -- a substring test on the raw text, not a line match,
    which is reproduced verbatim. The return code is deliberately not consulted:
    ``failed_when`` overrode it upstream.
    """
    return any(marker in stdout for marker in SUCCESS_MARKERS)


def install_package(family: str, package: str) -> Deploy:
    """``Ensure pecl is installed (if configured)``, one request per family.

    The upstream task named the generic ``package`` module, which resolves to the
    machine's own manager; this stage picks the same one explicitly (D3) and
    shares the task name across both branches. The caller only builds this deploy
    when :attr:`PhpPeclVars.install_pecl` is on, so the Ansible ``when:`` gate
    lives there rather than on the request.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if family == "RedHat":
            yield op(
                dnf.packages,
                name=INSTALL_NAME,
                packages=(package,),
                sudo=True,
            )
        else:
            yield op(
                apt.packages,
                name=INSTALL_NAME,
                packages=(package,),
                sudo=True,
            )

    return deploy


# --- the role ----------------------------------------------------------------


def php_pecl(v: VarsSet[PhpPeclVars]) -> Deploy:
    """Install PECL extensions on Ubuntu and RedHat hosts with the system ``pecl``.

    Args:
        v: The role's resolved variables, one :class:`PhpPeclVars` per host
            (``resolve_vars(PhpPeclVars, "php_pecl", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        CommandError: An extension install printed neither success marker (D6).
            An ``act`` barrier's ``Result`` is data, so the body checks it
            itself; the remaining extensions of the list never run.
        CommandNotFoundError: ``pecl`` is not on the host -- the prerequisite the
            upstream Galaxy dependency supplied (D8). Exit 127 raises this
            ``CommandError`` subclass on the transport, and such output carries
            no ``install ok:`` for the body's check either.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # Wave 0, on its gate only: the package that provides the ``pecl``
        # binary. It is the role's only request, so it is also the only thing
        # the report can call changed (D5).
        if hv.install_pecl:
            yield from install_package(host.family, hv.package or PECL_PACKAGE)(host)

        # One barrier per extension, in the ``with_items`` order. Each act
        # closes the wave it ends: the first one closes wave 0, request and all,
        # and every later one closes a wave holding just that barrier. The
        # command runs on every pass, converged included -- ``pecl`` itself
        # answers ``already installed``, which is the marker read here (D5, D6).
        for extension in hv.extensions:
            command = pecl_install_command(hv, extension)
            result = yield act(
                Shell,
                command=command,
                name=extension_install_name(extension),
                sudo=True,
            )
            if not pecl_succeeded(result["stdout"]):
                raise CommandError(
                    host.name,
                    command,
                    result["exit_status"],
                    result["stderr"],
                )

    return deploy


__all__ = [
    "PhpPeclVars",
    "php_pecl",
]
