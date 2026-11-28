# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The PHP MySQL role (migrated from ``geerlingguy.php-mysql``).
#
# Installs the PHP MySQL extension package on Ubuntu and RedHat hosts -- the
# one task the upstream role has -- and runs the two handlers that task
# notifies: ``restart webserver``, then the chained ``restart php-fpm``.
# :func:`php_mysql` is the whole task list and :class:`PhpMySqlVars` is
# ``defaults/main.yml`` plus the ``php_mysql_package`` fact, bound from the
# inventory entry's ``php_mysql`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- exactly what
# the upstream role supports: its two tasks are guarded ``when: os_family ==
# 'Debian'`` / ``'RedHat'``, it ships ``vars/Debian.yml`` and ``vars/RedHat.yml``,
# and its CI matrix tests ``ubuntu2404``, ``debian12`` and ``rockylinux9``.
# Alpine has **no upstream path at all** -- ``include_vars`` would look for a
# nonexistent ``Alpine.yml`` and neither install task would run -- so it stays
# outside :data:`TARGET_FAMILIES` as parity, not scope: a host outside the two
# families returns before its first ``yield`` and emits no requests, no
# barriers and no log lines at all.
#
# The stream carries two waves on a converged host, three on the run that
# installs (design doc section 5.7):
#
# 0. ``fact(LinuxDistribution)`` -- on Ubuntu the major version selects the PHP
#    version, which fixes the package name and the default FPM unit (the
#    dependency role's ``php_default_version_debian`` chain, D3); inert on
#    RedHat, where both names are static, kept because the upstream
#    ``include_vars`` resolved the same variables on every target host.
# 1. :func:`install` -- ``apt.packages`` or ``dnf.packages`` (with
#    ``enable_repos`` from ``php_enablerepo``), under the role's own task name
#    -- closed by ``checkpoint("install done")``, which **is** the play-end
#    ``notify`` of both handlers.
# 2. :func:`handler` -- ``Restart <webserver> (handler)`` and the chained
#    ``Restart <fpm> (handler)``, each on its own gate; on a converged host the
#    checkpoint names nobody, the handler yields no request, and this wave is
#    not appended at all.
#
# No template engine is needed -- the role ships no templates -- so this module
# never imports :mod:`reemote.roles._render` and needs no ``reemote[templates]``
# extra. No outputs dataclass either -- nothing in the corpus consumes any --
# so the body returns ``None`` on every path, including the guard.
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the ``include_vars`` dispatch and the two ``when: os_family ==``
#   guards become the body's opening family check and one ``host.family``
#   branch: the Ubuntu request is ``apt.packages`` named
#   ``Install PHP MySQL dependencies (Debian)``, the RedHat one
#   ``dnf.packages`` named ``... (RedHat)`` -- the two task names verbatim,
#   which is what keeps the single :data:`NOTIFYING` set honest.
# * **D2** the notified handlers live in the *dependency* role
#   (``geerlingguy.php`` ships ``handlers/main.yml``; this role ships none),
#   and reemote has no cross-role handler registry. The role therefore carries
#   the handlers' effective behaviour itself: two daemon-name variables
#   defaulting to the dependency's per-family values (``apache2``/``httpd``,
#   ``php<version>-fpm``/``php-fpm``) and its three gates (``enable_webserver``
#   for the webserver handler, ``enable_php_fpm`` and ``fpm_state ==
#   'started'`` for the FPM one). Composing the :mod:`reemote.roles.php` role
#   first is still the faithful way to get the rest of the dependency, but
#   unlike :mod:`reemote.roles.php_xdebug` this role cannot ``yield from`` it:
#   php is Ubuntu-only and this role must run its RedHat branch too.
# * **D3** ``vars/Debian.yml``'s literal ``default("7.4")`` never fires inside
#   the declared dependency chain -- the php role resolves
#   ``php_default_version_debian`` from its Ubuntu version table -- so the
#   resolution is :func:`~reemote.roles.php.php_version` imported from that
#   role, keeping this package name in lockstep with the PHP the stack
#   installs (the README's ``php8.2-mysql`` example is the Debian fallback the
#   same function implements). The role variable's field is named
#   ``default_version_debian`` for the same reason.
# * **D4** the play-end ``notify`` becomes the in-stream checkpoint:
#   :func:`~reemote.handlers.changed_hosts` reads ``checkpoint("install
#   done")``'s report, so the restarts ride only the pass that actually
#   installed something, and the chained handler collapses to the documented
#   upstream-first listing -- the webserver request precedes the FPM one on
#   the same host, which is all the notification chain guaranteed.
# * **D5** ``php_enablerepo`` is the comma-separated string its README
#   documents (``"remi,epel"``); :func:`split_enablerepo` turns it into the
#   tuple ``dnf.packages(enable_repos=...)`` renders as one bare
#   ``--enablerepo=<id>`` per id -- Ansible's ``yum: enablerepo=`` spelling.
#   On Ubuntu it is inert, because the upstream role only reads it on the yum
#   task; the field stays so an existing inventory binds.
# * **D6** the role's implicit variable assumptions become pydantic
#   validation: ``default_version_debian`` must be dotted digits if set (the
#   same check :class:`~reemote.roles.php.PhpVars` runs), the two FPM fields
#   are :data:`~typing.Literal`s, and a bad value raises ``ValidationError``
#   -- a ``ValueError``, so the runner maps it -- before any host is contacted.
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import Host
from ..modules import apt, dnf
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint, fact
from .php import FPM_HANDLER_ACTIONS, daemon_names, php_version

# --- role constants (defaults/main.yml + vars/*.yml, target families) --------

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines. The upstream
#: role's two tasks guard on the Debian and RedHat families, its ``vars``
#: directory ships exactly ``Debian.yml`` and ``RedHat.yml``, and its CI tests
#: ``ubuntu2404``, ``debian12`` and ``rockylinux9`` -- Alpine has no path at
#: all (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``vars/RedHat.yml``'s ``__php_mysql_package``, verbatim. The README notes
#: the software-collections spelling (``php72-php-mysqlnd``) as an override
#: case, not a default.
REDHAT_PACKAGE = "php-mysqlnd"

#: The dependency role's RedHat daemon defaults this role inherits as its own
#: fallbacks (D2): ``vars/RedHat.yml``'s ``__php_webserver_daemon`` and
#: ``__php_fpm_daemon``. The Debian defaults (``apache2``, ``php<version>-fpm``)
#: come with :func:`~reemote.roles.php.daemon_names`, imported from the php
#: role itself.
REDHAT_WEBSERVER_DAEMON = "httpd"
REDHAT_FPM_DAEMON = "php-fpm"

#: The two task names, verbatim -- the notification channel both install
#: branches carry into the one checkpoint read (D1).
NOTIFYING = frozenset(
    {
        "Install PHP MySQL dependencies (RedHat)",
        "Install PHP MySQL dependencies (Debian)",
    }
)


# --- variables ---------------------------------------------------------------


class PhpMySqlVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``php_mysql`` role mapping, so ``enablerepo`` there sets
    :attr:`enablerepo` (Ansible's ``php_enablerepo``). :attr:`package` is the
    ``php_mysql_package`` fact the role sets from ``vars/<OS>.yml`` unless the
    operator defined it -- the full name override the README documents for
    software collections or old RHEL 7 ``php-mysql`` spellings.

    The five handler fields (D2) carry the dependency role's variables under
    the same bare names :class:`~reemote.roles.php.PhpVars` uses, so one
    operator value moves both roles when they are composed.

    The model is frozen, and :attr:`enablerepo` -- the only value that reaches
    an ``op()`` call after a pure split -- yields a ``tuple`` of strings, so
    every request stays hashable (design doc section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``null`` falls back to the family's package name, as the role's
    #: ``set_fact`` + ``vars`` chain does.
    package: str | None = None
    #: RedHat-only, comma-separated (``"remi,epel"``); inert on Ubuntu (D5).
    enablerepo: str = ""
    #: ``php_default_version_debian``: Ubuntu-only version interpolation (D3).
    default_version_debian: str | None = None

    # --- handler carry-overs (the dependency role's variables, D2) ----------
    #: Gates the ``restart webserver`` handler; the install notifies regardless.
    enable_webserver: bool = True
    #: Gates the ``restart php-fpm`` handler, together with :attr:`fpm_state`.
    enable_php_fpm: bool = False
    #: ``null`` falls back to ``apache2`` (Ubuntu) / ``httpd`` (RedHat).
    webserver_daemon: str | None = None
    #: ``null`` falls back to ``php<version>-fpm`` / ``php-fpm``.
    fpm_daemon: str | None = None
    #: The dependency's FPM service state: the handler runs only on
    #: ``"started"`` -- restarting the FPM unit of a deliberately stopped
    #: service is not what the play would do.
    fpm_state: Literal["started", "stopped", "restarted", "reloaded"] = "started"
    #: The verb the FPM handler uses; ``restarted`` (the dependency's default)
    #: and ``reloaded`` mean ``systemctl restart`` / ``reload``, ``started``
    #: means "make sure it is running" (the php role's ``FPM_HANDLER_ACTIONS``).
    fpm_handler_state: Literal["restarted", "reloaded", "started"] = "restarted"

    @field_validator("default_version_debian")
    @classmethod
    def _version_shape(cls, value: str | None) -> str | None:
        """``php_default_version_debian`` must be dotted digits if it is set.

        The same check :class:`~reemote.roles.php.PhpVars` runs on the
        same-named field, spelled out locally the way
        :mod:`reemote.roles.php_xdebug` spells out its own version check.
        """
        if value is not None and not all(part.isdigit() for part in value.split(".")):
            raise ValueError(f"php_default_version_debian must be dotted digits, got {value!r}")
        return value


# --- frozen per-host resolution ----------------------------------------------


@dataclass(frozen=True)
class PhpMySqlResolution:
    """One host's frozen install and handler targets.

    Built once, right after the distribution barrier, by
    :func:`resolve_mysql`: the package tuple, the (Ubuntu-only) ``--enablerepo``
    ids and the two daemon names. Every request the stream then yields is a
    pure function of this object and the checkpoint's host sets.
    """

    packages: tuple[str, ...]
    enable_repos: tuple[str, ...]
    webserver_daemon: str
    fpm_daemon: str


def split_enablerepo(value: str) -> tuple[str, ...]:
    """``php_enablerepo: "remi,epel"`` -> ``("remi", "epel")``.

    Blank parts and surrounding whitespace are dropped, so the default empty
    string (and a trailing comma) yields ``()`` -- which
    :func:`~reemote.modules.dnf.packages` renders as no ``--enablerepo`` flag
    at all (D5).
    """
    return tuple(part.strip() for part in value.split(",") if part.strip())


def resolve_mysql(
    hv: PhpMySqlVars, family: str, distribution: dict[str, Any]
) -> PhpMySqlResolution:
    """Resolve one host's package name, repo scope and handler daemons.

    The package is the explicit override, else the family's name -- on Ubuntu
    interpolated with the php role's resolved version (D3). The daemon names
    are the dependency role's per-family defaults unless overridden (D2); on
    Ubuntu :func:`~reemote.roles.php.daemon_names` supplies ``apache2`` and
    ``php<version>-fpm`` from the same version the package name used.
    """
    if family == "RedHat":
        package = hv.package or REDHAT_PACKAGE
        webserver = hv.webserver_daemon or REDHAT_WEBSERVER_DAEMON
        fpm = hv.fpm_daemon or REDHAT_FPM_DAEMON
        return PhpMySqlResolution(
            packages=(package,),
            enable_repos=split_enablerepo(hv.enablerepo),
            webserver_daemon=webserver,
            fpm_daemon=fpm,
        )
    version = php_version(hv, distribution)
    package = hv.package or f"php{version}-mysql"
    webserver, fpm = daemon_names(hv, version)
    return PhpMySqlResolution(
        packages=(package,),
        # apt has no transaction-scoping flag and upstream never read
        # php_enablerepo on the Debian side (D5).
        enable_repos=(),
        webserver_daemon=webserver,
        fpm_daemon=fpm,
    )


# --- helper deploys ----------------------------------------------------------


def install(family: str, packages: tuple[str, ...], enable_repos: tuple[str, ...]) -> Deploy:
    """``tasks/main.yml``'s two install tasks, one per family.

    The family branch is decided once by the caller, not per request: the
    Ubuntu path is the plain ``apt.packages`` (no cache refresh -- the role
    runs ``apt`` without ``update_cache`` either), the RedHat path carries
    ``enable_repos`` exactly as the ``yum`` task carried ``enablerepo`` (D5).
    Each request keeps its upstream task name -- the notification channel
    :data:`NOTIFYING` reads.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if family == "RedHat":
            yield op(
                dnf.packages,
                name="Install PHP MySQL dependencies (RedHat)",
                packages=packages,
                enable_repos=enable_repos,
                sudo=True,
            )
        else:
            yield op(
                apt.packages,
                name="Install PHP MySQL dependencies (Debian)",
                packages=packages,
                sudo=True,
            )

    return deploy


def handler(
    rv: PhpMySqlResolution,
    hv: PhpMySqlVars,
    webserver_hosts: frozenset[str],
    fpm_hosts: frozenset[str],
) -> Deploy:
    """The dependency role's handlers: ``restart webserver``, then ``restart php-fpm``.

    The chain collapses to an upstream-first service listing (the documented
    handler-chaining recipe, the same shape :mod:`reemote.roles.php` uses):
    this host's webserver request is yielded before its FPM request, which is
    all the notification chain guaranteed. The caller has already applied the
    upstream ``when`` gates (D2), and :func:`~reemote.handlers.service_handler`
    acts only on the hosts it is given -- an empty set yields no request, the
    converged no-op Ansible's handler gives for free. ``restarted`` is
    stateless and always reports a change on the pass it runs, faithful to
    Ansible's service module; the FPM verb comes from the dependency's
    ``php_fpm_handler_state`` mapping.
    """
    webserver = service_handler(webserver_hosts, (rv.webserver_daemon,), action="restarted")
    fpm = service_handler(
        fpm_hosts, (rv.fpm_daemon,), action=FPM_HANDLER_ACTIONS[hv.fpm_handler_state]
    )

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield from webserver(host)
        yield from fpm(host)

    return deploy


# --- the role ----------------------------------------------------------------


def php_mysql(v: VarsSet[PhpMySqlVars]) -> Deploy:
    """Install the PHP MySQL extension on Ubuntu and RedHat hosts, and run the handlers.

    Args:
        v: The role's resolved variables, one :class:`PhpMySqlVars` per host
            (``resolve_vars(PhpMySqlVars, "php_mysql", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # Wave 0: the version lookup the dependency chain ran before this
        # role's first task (D3). Inert on RedHat, kept uniform because the
        # upstream include_vars resolved these variables on every host.
        distribution = yield fact(LinuxDistribution)
        rv = resolve_mysql(hv, host.family, distribution)

        # Wave 1: the one package, closed by the checkpoint that *is* the
        # task's two notifies. It must immediately follow the stage it
        # reports on -- a checkpoint placed after the handler wave would read
        # the handler's own entries and notify nobody.
        yield from install(host.family, rv.packages, rv.enable_repos)(host)
        report = yield checkpoint("install done")
        notified = changed_hosts(report, NOTIFYING)

        # The handlers' upstream gates, applied to the same notified set:
        # the webserver handler only with php_enable_webserver, the FPM one
        # only while the FPM service is supposed to be running (D2).
        webserver_hosts = notified if hv.enable_webserver else frozenset()
        fpm_hosts = notified if (hv.enable_php_fpm and hv.fpm_state == "started") else frozenset()

        # Wave 2: the handler, only on the hosts the checkpoint selected.
        yield from handler(rv, hv, webserver_hosts, fpm_hosts)(host)

    return deploy


__all__ = ["PhpMySqlVars", "php_mysql"]
