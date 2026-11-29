# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The PHP Redis role (migrated from ``geerlingguy.php-redis``).
#
# Installs the PhpRedis extension package -- the only task on the role's default
# path -- and runs the two handlers that task notifies: ``restart webserver``,
# then the chained ``restart php-fpm``. :func:`php_redis` is the whole default
# task list and :class:`PhpRedisVars` is ``defaults/main.yml`` plus the
# ``php_redis_package`` fact, bound from the inventory entry's ``php_redis`` role
# mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- exactly what
# the upstream role supports: its two install tasks are guarded ``when:
# ansible_facts.os_family == 'Debian'`` / ``'RedHat'``, it ships
# ``vars/Debian.yml`` and ``vars/RedHat.yml``, ``meta`` declares Debian and
# Ubuntu, and the CI matrix runs ``rockylinux9`` and ``ubuntu2204``. Alpine has
# **no upstream path at all** -- ``include_vars`` would look for a nonexistent
# ``Alpine.yml`` and neither install task would run -- so it stays outside
# :data:`TARGET_FAMILIES` as parity, not scope: a host outside the two families
# returns before its first ``yield`` and emits no requests, no barriers and no
# log lines at all.
#
# The stream carries three waves on the run that installs and two on a settled
# host, on **both** families (design doc section 5.7). That symmetry is this
# role's shape: unlike the sibling :mod:`~reemote.roles.php_memcached` role,
# there is no repository step ahead of the install, so nothing adds a wave:
#
# 0. ``fact(LinuxDistribution)`` -- inert for the package name, which is static
#    per family here, but it still resolves the ``php<version>-fpm`` unit the
#    carried handler restarts, and the upstream ``include_vars`` resolved the
#    same variables on every host.
# 1. :func:`install` -- ``apt.packages`` on Ubuntu, ``dnf.packages`` (with
#    ``enable_repos`` from ``php_enablerepo``, whose upstream default is
#    ``epel``) on RedHat, under the role's own task name -- closed by
#    ``checkpoint("install done")``, which **is** the play-end ``notify`` of
#    both handlers.
# 2. :func:`handler` -- ``Restart <webserver> (handler)`` and the chained
#    ``Restart <fpm> (handler)``, each on its own gate; on a converged host the
#    checkpoint names nobody, the handler yields no request, and this wave is
#    not appended at all.
#
# No template engine is needed -- the role ships no templates on its default
# path -- so this module never imports :mod:`reemote.roles._render` and needs no
# ``reemote[templates]`` extra. No outputs dataclass either -- nothing in the
# corpus consumes any -- so the body returns ``None`` on every path, including
# the family guard.
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the ``include_vars`` dispatch and the four ``when`` clauses become
#   the body's opening family check and one ``host.family`` branch: the Ubuntu
#   request is ``apt.packages`` named ``Install PhpRedis extension (Debian).``,
#   the RedHat one ``dnf.packages`` named ``... (RedHat).`` -- both task names
#   verbatim, periods included, which is what keeps the single :data:`NOTIFYING`
#   set honest. The two ``vars/<OS>.yml`` values freeze to :data:`DEBIAN_PACKAGE`
#   and :data:`REDHAT_PACKAGE`; the latter is upstream's ``php-pecl-redis5``,
#   the Redis 5 series spelling for RHEL 9, not ``php-pecl-redis``.
# * **D2** the notified handlers live in the *dependency* role
#   (``geerlingguy.php`` ships ``handlers/main.yml``; this role ships none),
#   and reemote has no cross-role handler registry. The role therefore carries
#   the handlers' effective behaviour itself: two daemon-name variables
#   defaulting to the dependency's per-family values (``apache2``/``httpd``,
#   ``php<version>-fpm``/``php-fpm``) and its three gates (``enable_webserver``
#   for the webserver handler, ``enable_php_fpm`` and ``fpm_state ==
#   'started'`` for the FPM one) -- the :mod:`~reemote.roles.php_mysql`
#   precedent. Composing :mod:`reemote.roles.php` first is still the faithful
#   way to get the rest of the dependency, but this role cannot ``yield from``
#   it: php is Ubuntu-only and the RedHat branch has to run too.
# * **D3** ``php_enablerepo`` defaults to ``"epel"`` here, not the empty string
#   its sibling roles use, because that is the literal in
#   ``defaults/main.yml`` -- so the RedHat install runs
#   ``dnf install -y --enablerepo=epel php-pecl-redis5`` unless the operator
#   sets :attr:`PhpRedisVars.enablerepo` to ``""`` (which drops the flag exactly
#   as Ansible's ``default(omit, true)`` does) or to ``"remi,epel"`` as the
#   README suggests. :func:`split_enablerepo` turns the comma-separated string
#   into the tuple ``dnf.packages(enable_repos=...)`` renders as one bare
#   ``--enablerepo=<id>`` per id. On Ubuntu it is inert, because upstream reads
#   it only on the yum task.
# * **D4** the opt-in build-from-source branch (``php_redis_install_from_source``,
#   default ``false``) is **scoped out** and ``true`` **fails fast at variable
#   resolution** -- rejecting beats ignoring, the ``git``/``drush``/``ruby``
#   precedent. That branch is five tasks: a ``git`` clone, ``phpize``, the
#   configure script, ``make``/``make install``, and a ``copy`` of
#   ``files/redis.ini``, each of the middle three gated on a ``creates:`` path
#   read from the dependency role's ``php_extension_conf_paths``. Its sub-knobs
#   (``php_redis_source_repo``, ``php_redis_source_version``,
#   ``php_redis_source_clone_dir``, ``php_redis_source_configure_command``) are
#   not fields either, so ``extra="forbid"`` rejects them the same way.
# * **D5** the play-end ``notify`` becomes the in-stream checkpoint:
#   :func:`~reemote.handlers.changed_hosts` reads ``checkpoint("install
#   done")``'s report, so the restarts ride only the pass that actually
#   installed something, and the chained handler collapses to the documented
#   upstream-first listing -- the webserver request precedes the FPM one on the
#   same host, which is all the notification chain guaranteed.
# * **D6** the role's implicit variable assumptions become pydantic validation:
#   ``default_version_debian`` must be dotted digits if set (the same check
#   :class:`~reemote.roles.php.PhpVars` runs), the two FPM fields are
#   :data:`~typing.Literal`s, a non-empty ``package`` is required, and a bad
#   value raises ``ValidationError`` -- a ``ValueError``, so the runner maps it
#   -- before any host is contacted.
# * **D7** the role's ``molecule`` scaffolding stays out: the pre-task
#   ``apt: update_cache=yes`` (harness, not role behavior -- the role's own apt
#   task never asks for a refresh), the ``geerlingguy.redis``/``repo-epel``/
#   ``repo-remi`` plays and the ``redis-test.php`` post-task, which *verifies*
#   the extension against a live daemon. reemote has no test-phase hook, and the
#   role installs no Redis server itself, so the daemon's presence stays the
#   operator's business, exactly as the README frames it.
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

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
#: role's install tasks guard on the Debian and RedHat families, its ``vars``
#: directory ships exactly ``Debian.yml`` and ``RedHat.yml``, ``meta`` declares
#: Debian and Ubuntu, and its CI tests ``ubuntu2204`` and ``rockylinux9`` --
#: Alpine has no path at all (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``vars/Debian.yml``'s ``__php_redis_package``, verbatim. The literal
#: ``php-redis`` is upstream's own answer -- no version interpolation, unlike
#: the ``php{{ php_default_version_debian }}-mysql`` the sibling php-mysql role
#: resolves -- so the Ubuntu path installs the package that tracks the distro's
#: default PHP (pin it with :attr:`PhpRedisVars.package` on a host whose PHP
#: comes from a third-party repository).
DEBIAN_PACKAGE = "php-redis"

#: ``vars/RedHat.yml``'s ``__php_redis_package``, verbatim: the PECL-built
#: package from EPEL/Remi, in its **Redis 5** series spelling (RHEL 9's
#: ``php-pecl-redis`` would be the Redis 6 client series).
REDHAT_PACKAGE = "php-pecl-redis5"

#: ``defaults/main.yml``'s ``php_enablerepo``, verbatim -- and *not* the empty
#: string the sibling php roles default to, so the RedHat install carries
#: ``--enablerepo=epel`` out of the box (D3).
DEFAULT_ENABLEREPO = "epel"

#: The dependency role's RedHat daemon defaults this role inherits as its own
#: fallbacks (D2): ``vars/RedHat.yml``'s ``__php_webserver_daemon`` and
#: ``__php_fpm_daemon``. The Debian defaults (``apache2``, ``php<version>-fpm``)
#: come with :func:`~reemote.roles.php.daemon_names`, imported from the php
#: role itself.
REDHAT_WEBSERVER_DAEMON = "httpd"
REDHAT_FPM_DAEMON = "php-fpm"

#: The two install task names, verbatim -- the notification channel both
#: branches carry into the one checkpoint read (D1, D5).
NOTIFYING = frozenset(
    {
        "Install PhpRedis extension (RedHat).",
        "Install PhpRedis extension (Debian).",
    }
)


# --- variables ---------------------------------------------------------------


class PhpRedisVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``php_redis`` role mapping, so ``enablerepo`` there sets
    :attr:`enablerepo` (Ansible's ``php_enablerepo``). :attr:`package` is the
    ``php_redis_package`` fact the role sets from ``vars/<OS>.yml`` unless the
    operator defined it -- the full-name override the README documents.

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
    #: RedHat-only, comma-separated (``"remi,epel"``); inert on Ubuntu (D3).
    #: The default is upstream's literal ``epel``, not an empty string.
    enablerepo: str = DEFAULT_ENABLEREPO
    #: ``php_redis_install_from_source``: scoped out; ``True`` fails fast at
    #: resolution time (deviation D4).
    install_from_source: bool = False
    #: ``php_default_version_debian``: the Ubuntu FPM unit name's version
    #: (D2). Never reaches the package name, which is static here (D1).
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

    @field_validator("package")
    @classmethod
    def _package_non_empty(cls, value: str | None) -> str | None:
        """An override must name a package; ``null`` means "use the family's".

        An empty string would reach ``apt.packages(packages=("",))`` and fail
        inside the transaction, where Ansible's ``apt: name=""`` fails just as
        late -- so the check simply moves it earlier (D6).
        """
        if value is not None and not value.strip():
            raise ValueError("php_redis_package must be a non-empty package name")
        return value

    @field_validator("default_version_debian")
    @classmethod
    def _version_shape(cls, value: str | None) -> str | None:
        """``php_default_version_debian`` must be dotted digits if it is set.

        The same check :class:`~reemote.roles.php.PhpVars` runs on the
        same-named field, spelled out locally the way
        :mod:`reemote.roles.php_mysql` spells out its own.
        """
        if value is not None and not all(part.isdigit() for part in value.split(".")):
            raise ValueError(f"php_default_version_debian must be dotted digits, got {value!r}")
        return value

    @model_validator(mode="after")
    def _reject_scoped_out(self) -> "PhpRedisVars":
        """Fail fast on the build-from-source branch this migration scopes out.

        Raised while the variables are resolved, so before any host is
        contacted -- the ``git``/``drush``/``ruby`` precedent (D4).
        """
        if self.install_from_source:
            raise ValueError(
                "php_redis_install_from_source is scoped out of this migration "
                "(the role's build-from-source branch is opt-in); leave it false "
                "-- the default path installs PhpRedis from the OS package archive"
            )
        return self


# --- frozen per-host resolution ----------------------------------------------


@dataclass(frozen=True)
class PhpRedisResolution:
    """One host's frozen install and handler targets.

    Built once, right after the distribution barrier, by :func:`resolve_redis`:
    the package tuple, the (RedHat-only) ``--enablerepo`` ids and the two daemon
    names. Every request the stream then yields is a pure function of this
    object and the checkpoint's host sets.
    """

    packages: tuple[str, ...]
    enable_repos: tuple[str, ...]
    webserver_daemon: str
    fpm_daemon: str


def split_enablerepo(value: str) -> tuple[str, ...]:
    """``php_enablerepo: "remi,epel"`` -> ``("remi", "epel")``.

    Blank parts and surrounding whitespace are dropped, so an explicitly empty
    string (and a trailing comma) yields ``()`` -- which
    :func:`~reemote.modules.dnf.packages` renders as no ``--enablerepo`` flag at
    all, the ``default(omit, true)`` behavior the yum task relied on (D3).
    """
    return tuple(part.strip() for part in value.split(",") if part.strip())


def resolve_redis(
    hv: PhpRedisVars, family: str, distribution: dict[str, Any]
) -> PhpRedisResolution:
    """Resolve one host's package name, repo scope and handler daemons.

    The package is the explicit override, else the family's frozen name --
    static on both branches (D1). The daemon names are the dependency role's
    per-family defaults unless overridden (D2); on Ubuntu
    :func:`~reemote.roles.php.daemon_names` supplies ``apache2`` and
    ``php<version>-fpm`` from the php role's resolved version, which is the only
    thing the distribution barrier is needed for.
    """
    if family == "RedHat":
        package = hv.package or REDHAT_PACKAGE
        webserver = hv.webserver_daemon or REDHAT_WEBSERVER_DAEMON
        fpm = hv.fpm_daemon or REDHAT_FPM_DAEMON
        return PhpRedisResolution(
            packages=(package,),
            # Upstream's yum task is the only reader of php_enablerepo (D3).
            enable_repos=split_enablerepo(hv.enablerepo),
            webserver_daemon=webserver,
            fpm_daemon=fpm,
        )
    version = php_version(hv, distribution)
    package = hv.package or DEBIAN_PACKAGE
    webserver, fpm = daemon_names(hv, version)
    return PhpRedisResolution(
        packages=(package,),
        # apt has no transaction-scoping flag and upstream never read
        # php_enablerepo on the Debian side (D3).
        enable_repos=(),
        webserver_daemon=webserver,
        fpm_daemon=fpm,
    )


# --- helper deploys ----------------------------------------------------------


def install(family: str, packages: tuple[str, ...], enable_repos: tuple[str, ...]) -> Deploy:
    """``tasks/main.yml``'s two install tasks, one per family.

    The family branch is decided once by the caller, not per request: the
    Ubuntu path is the plain ``apt.packages`` (no cache refresh -- the role runs
    ``apt`` without ``update_cache``, and the molecule pre-task that does is
    harness scaffolding, not role behavior, D7), the RedHat path carries
    ``enable_repos`` exactly as the ``yum`` task carried ``enablerepo`` (D3).
    Each request keeps its upstream task name -- the notification channel
    :data:`NOTIFYING` reads.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if family == "RedHat":
            yield op(
                dnf.packages,
                name="Install PhpRedis extension (RedHat).",
                packages=packages,
                enable_repos=enable_repos,
                sudo=True,
            )
        else:
            yield op(
                apt.packages,
                name="Install PhpRedis extension (Debian).",
                packages=packages,
                sudo=True,
            )

    return deploy


def handler(
    rv: PhpRedisResolution,
    hv: PhpRedisVars,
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


def php_redis(v: VarsSet[PhpRedisVars]) -> Deploy:
    """Install the PhpRedis extension on Ubuntu and RedHat hosts, and run the handlers.

    Args:
        v: The role's resolved variables, one :class:`PhpRedisVars` per host
            (``resolve_vars(PhpRedisVars, "php_redis", inventory)``).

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
        # role's first task. It feeds only the carried handler's unit name
        # here -- both package names are static (D1) -- and is inert on RedHat,
        # kept uniform because the upstream include_vars resolved these
        # variables on every host.
        distribution = yield fact(LinuxDistribution)
        rv = resolve_redis(hv, host.family, distribution)

        # The install wave: the one package, closed by the checkpoint that *is*
        # the task's two notifies. It must immediately follow the stage it
        # reports on -- a checkpoint placed after the handler wave would read
        # the handler's own entries and notify nobody. There is no repository
        # step ahead of it, unlike the sibling php_memcached role (D1).
        yield from install(host.family, rv.packages, rv.enable_repos)(host)
        report = yield checkpoint("install done")
        notified = changed_hosts(report, NOTIFYING)

        # The handlers' upstream gates, applied to the same notified set:
        # the webserver handler only with php_enable_webserver, the FPM one
        # only while the FPM service is supposed to be running (D2).
        webserver_hosts = notified if hv.enable_webserver else frozenset()
        fpm_hosts = notified if (hv.enable_php_fpm and hv.fpm_state == "started") else frozenset()

        # The handler wave, only on the hosts the checkpoint selected.
        yield from handler(rv, hv, webserver_hosts, fpm_hosts)(host)

    return deploy


__all__ = ["PhpRedisVars", "php_redis"]
