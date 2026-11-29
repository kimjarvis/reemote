# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Redis role (migrated from ``geerlingguy.redis``).
#
# Installs Redis on Ubuntu and RedHat hosts: the ``/etc/redis`` configuration
# directory, the rendered ``/etc/redis/redis.conf`` and its metadata companion,
# the family's Redis package (``redis-server`` via apt, ``redis`` via dnf), the
# started-and-enabled service (``redis-server`` / ``redis``); a config change
# queues the role's one handler, ``restart redis``. :func:`redis` is the whole
# task list and the handler, :class:`RedisVars` is ``defaults/main.yml`` (plus
# the family-dispatched ``__redis_package`` the ``set_fact`` task copies into
# ``redis_package``), bound from the inventory entry's ``redis`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- the two the
# upstream role's ``vars/<OS>.yml`` pair ships (its meta platforms name Debian,
# Ubuntu, RedHat and CentOS; there is no Alpine vars file, so no Alpine target
# here). A host outside the families returns before its first ``yield`` and
# emits no requests, no barriers and no log lines at all. Because the vars split
# only by OS family -- not by release -- the ``include_vars`` dispatch collapses
# to frozen per-family tables: no ``LinuxDistribution`` barrier exists (the
# memcached precedent).
#
# The stream is two waves and one checkpoint:
#
# 0. :func:`configure` -- the configuration directory, the rendered config
#    install and its metadata companion (both notify), the package, and the
#    started/armed service -- closed by ``checkpoint("configure done")``.
# 1. :func:`handler` -- ``restart redis``, only on the hosts that checkpoint
#    selected. An empty notification set yields no request, the converged no-op
#    Ansible's handler gives for free.
#
# **No facts at all**, and no cache refresh either: the role's Debian path
# carries no ``update_cache``, so the checkpoint is the only barrier in the whole
# role. What the role *does* carry, and this migration keeps, is a *family-*
# specific ordering: on Debian the package install starts Redis immediately, so
# ``tasks/main.yml`` runs :func:`configure`'s file tasks **before** the apt task
# -- e.g. so Redis can start on hosts with IPv6 disabled -- while on RedHat
# ``tasks/main.yml`` comments that an RPM install may replace or back up a
# pre-existing config, so the same file tasks run **after** the dnf task. The
# request order inside the single wave reproduces each sequence exactly:
# directory, config, companion, package, service on Ubuntu; package, directory,
# config, companion, service on RedHat.
#
# Prerequisites: the config render uses Jinja2 (the ``{% if %}`` guards and the
# three ``{% for %}`` loops of ``templates/redis.conf.j2``), imported only
# through :mod:`reemote.roles._render` inside :func:`render_redis_conf`, so
# importing this module never requires it -- rendering the config needs the
# ``reemote[templates]`` extra.
#
# Deviations from the Ansible role, all deliberate:
#
# * the host-family guard is the body's opening ``if``, not a ``when=`` on
#   every request: an off-target host emits no requests and no ``[skipped]``
#   log lines.
# * ``ansible_managed`` is frozen to the literal ``Ansible managed`` (D1):
#   Ansible's ansible.cfg default is a *timestamped* string, which would
#   rewrite the config on every run and fire the restart handler forever.
#   The ``{% for %}``/``{% if %}`` template itself is shared verbatim: the
#   family differences (the pidfile's daemon name, the two modes) enter only
#   through the vars-table context and the plan (D7).
# * the ``include_vars``/``set_fact`` pair collapses to per-family tables and
#   fields (D2): ``__redis_package`` becomes :attr:`RedisVars.package`'s
#   ``None`` default -- unset means "the family's :data:`PACKAGE_DEFAULTS`
#   entry" (the README documents ``redis_package`` as user-overridable, and
#   both vars files define it), while ``redis_daemon``, the paths and the two
#   modes are frozen tables -- they are vars table entries, not documented
#   overrides.
# * a ``files.file`` metadata companion is added, and its name notifies (D3):
#   ``files.install``'s idempotence is content-only, so an owner/mode ``0640``
#   drift on unchanged content would never converge, while Ansible's template
#   module reports a change on owner/group/mode drift too (the java/memcached
#   companion precedent).
# * the RedHat path is now a target (D4): a Phase 0 decision widened to the
#   two families the upstream vars tables ship. ``redis_enablerepo`` is live
#   only on the RedHat install request -- it threads
#   ``dnf.packages(enable_repos=...)`` and is omitted when empty (Ansible's
#   ``default(omit, true)``), the git role's precedent. The Archlinux branch
#   stays scoped out: reemote ships no pacman.
# * the config file and directory are owned ``redis:redis``, not the template
#   task's implicit ``root:root`` (D6): the packaged unit runs
#   ``User=redis``, so a root-owned ``0640`` config is unreadable to the daemon
#   and the first handler restart after such a write fails with
#   ``Permission denied``. ``redis:redis`` is also the end state the packaging
#   itself converges to on both families (dpkg re-owns the directory on
#   install; the EL package owns its shipped ``redis.conf`` ``redis:redis``).
# * type gates move to :class:`RedisVars` (D5): a wrongly typed variable is a
#   pydantic rejection at ``resolve_vars`` time, before any host is contacted,
#   not a render-time surprise. Pydantic's lax mode still coerces a numeric
#   string (``"6380"``) into an :class:`int` field -- the repo-wide convention
#   (memcached's :attr:`~reemote.roles.memcached.MemcachedVars.port` behaves
#   the same) -- and the render is identical either way.
# * the single bundled template keeps one Jinja2 context across families (D7):
#   ``{{ redis_daemon }}`` in the ``pidfile`` line renders from the family's
#   :data:`SERVICES` entry, exactly as the ``include_vars`` filled it, so
#   Ubuntu keeps ``redis-server.pid`` and RedHat ``redis.pid``.
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint

# --- role constants (defaults/main.yml + vars/<OS>.yml, both target families) --

#: The families the role runs on -- the two the upstream ``vars/<OS>.yml`` pair
#: ships (plus Archlinux, which reemote does not cover). Anything else returns
#: before its first ``yield`` and emits no requests, no barriers and no log
#: lines at all.
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")

#: ``vars/<OS>.yml``'s ``__redis_package`` per family -- what the ``set_fact``
#: task copies into ``redis_package`` when the user has not defined it. It
#: becomes :attr:`RedisVars.package`'s ``None`` substitution (D2).
PACKAGE_DEFAULTS: dict[str, str] = {
    "Ubuntu": "redis-server",
    "RedHat": "redis",
}

#: ``vars/<OS>.yml``'s ``redis_daemon`` per family: on Debian the unit is named
#: after the package, on RedHat after the tarball. The service task, the
#: ``restart redis`` handler and the template's ``pidfile`` line act on it
#: (D7).
SERVICES: dict[str, str] = {
    "Ubuntu": "redis-server",
    "RedHat": "redis",
}

#: ``redis_conf_path`` in *both* vars files and its directory, frozen: neither
#: family overrides the destination, so they are constants, not variables (the
#: ``dirname`` the file task takes is :data:`CONF_DIR`).
CONF_PATH = "/etc/redis/redis.conf"
CONF_DIR = "/etc/redis"

#: ``vars/<OS>.yml``'s ``redis_conf_dir_mode`` / ``redis_conf_mode`` per
#: family: the setgid ``02770`` directory and ``0640`` config Debian expects,
#: the plain ``0750`` directory and world-readable ``0644`` config RedHat
#: ships.
CONF_DIR_MODES: dict[str, str] = {
    "Ubuntu": "02770",
    "RedHat": "0750",
}
CONF_MODES: dict[str, str] = {
    "Ubuntu": "0640",
    "RedHat": "0644",
}

#: The owner of the directory and the config file on both families: the
#: packaged unit's ``User=redis``/``Group=redis``, so the daemon can read its
#: config (D6 -- the template task's implicit ``root:root`` would leave a
#: ``0640`` file the service cannot open on Debian).
CONF_USER = "redis"
CONF_GROUP = "redis"

#: ``templates/redis.conf.j2``, verbatim except the frozen ``ansible_managed``
#: header (D1). Rendered control-side by :func:`render_redis_conf` with
#: Ansible's whitespace defaults. The ``{% if %}`` guards and the ``{% for %}``
#: loops are why this role needs Jinja2 where a flat config would take an
#: f-string (the memcached/nginx precedent for the environment, php for not).
REDIS_CONF_TEMPLATE = """\
# Ansible managed

daemonize yes
pidfile /var/run/redis/{{ redis_daemon }}.pid
port {{ redis_port }}
bind {{ redis_bind_interface }}

{% if redis_unixsocket %}
unixsocket {{ redis_unixsocket }}
{% endif %}

timeout {{ redis_timeout }}

loglevel {{ redis_loglevel }}
logfile {{ redis_logfile }}

# To enable logging to the system logger, just set 'syslog-enabled' to yes,
# and optionally update the other syslog parameters to suit your needs.
# syslog-enabled no
# syslog-ident redis
# syslog-facility local0

databases {{ redis_databases }}

{% for save in redis_save %}
save {{ save }}
{% endfor %}

rdbcompression {{ redis_rdbcompression }}
dbfilename {{ redis_dbfilename }}
dir {{ redis_dbdir }}

# maxclients 128

{% if redis_maxmemory %}
maxmemory {{ redis_maxmemory }}
maxmemory-policy {{ redis_maxmemory_policy }}
maxmemory-samples {{ redis_maxmemory_samples }}
{% endif %}

appendonly {{ redis_appendonly }}
appendfsync {{ redis_appendfsync }}
no-appendfsync-on-rewrite no

{% for include in redis_includes %}
include {{ include }}
{% endfor %}

{% if redis_requirepass %}
requirepass {{ redis_requirepass }}
{% endif %}

{% for redis_disabled_command in redis_disabled_commands %}
rename-command {{ redis_disabled_command }} ""
{% endfor %}

{{ redis_extra_config }}
"""

#: The request names that queue ``restart redis`` -- the role's one ``notify:``
#: channel, which sits on the template task. The metadata companion joins it
#: because Ansible's template module reports a change on owner/group/mode drift
#: as well (D3). The directory task carries no ``notify`` in the role, so its
#: name is deliberately absent.
NOTIFY_RESTART: frozenset[str] = frozenset(
    {
        "Configure Redis",
        "Set Redis configuration attributes",
    }
)


# --- variables ---------------------------------------------------------------


class RedisVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``redis`` role mapping, so ``port`` there sets
    :attr:`port`. :attr:`package` has no ``defaults/main.yml`` entry; the role
    defines it through ``set_fact: redis_package={{ __redis_package }} when:
    redis_package is not defined``, where ``__redis_package`` comes from the
    family's vars file -- so ``None`` (not defined) makes the body substitute
    the family's :data:`PACKAGE_DEFAULTS` entry and an explicit key wins over
    it exactly as the extra variable won over the ``set_fact`` (D2).

    The model is frozen and hashable, so every sequence is a ``tuple`` (never a
    ``list``) and a value that reaches :func:`~reemote.core.op` hashes (design
    doc section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``redis_package``: the package name. ``None`` means "not defined" --
    #: the family's :data:`PACKAGE_DEFAULTS` entry applies (D2).
    package: str | None = None
    #: ``redis_enabled``: whether the unit starts on boot.
    enabled: bool = True
    #: ``redis_port``: the listen port (``port``).
    port: int = 6379
    #: ``redis_bind_interface``: the listen address (``bind``).
    bind_interface: str = "127.0.0.1"
    #: ``redis_unixsocket``: an empty string renders no ``unixsocket`` line,
    #: exactly as the template's ``{% if %}`` guard does.
    unixsocket: str = ""
    #: ``redis_timeout``: idle-client disconnect seconds (``timeout``).
    timeout: int = 300
    #: ``redis_loglevel``: one of the four levels the README enumerates.
    loglevel: Literal["debug", "verbose", "notice", "warning"] = "notice"
    #: ``redis_logfile``: the daemon log file (``logfile``).
    logfile: str = "/var/log/redis/redis-server.log"
    #: ``redis_databases``: the database count (``databases``).
    databases: int = 16
    #: ``redis_save``: snapshot rules, one ``<seconds> <writes>`` string each
    #: (``save`` lines); an empty tuple disables persistence.
    save: tuple[str, ...] = ("900 1", "300 10", "60 10000")
    #: ``redis_rdbcompression``: the ``rdbcompression`` yes/no flag.
    rdbcompression: Literal["yes", "no"] = "yes"
    #: ``redis_dbfilename``: the RDB basename (``dbfilename``).
    dbfilename: str = "dump.rdb"
    #: ``redis_dbdir``: the data directory (``dir``).
    dbdir: str = "/var/lib/redis"
    #: ``redis_maxmemory``: the byte cap; ``0`` renders no maxmemory block,
    #: as the template's ``{% if %}`` falsiness gate does.
    maxmemory: int = 0
    #: ``redis_maxmemory_policy``: the eviction policy (``maxmemory-policy``).
    maxmemory_policy: str = "noeviction"
    #: ``redis_maxmemory_samples``: the LRU sample count (``maxmemory-samples``).
    maxmemory_samples: int = 5
    #: ``redis_appendonly``: the AOF flag (``appendonly``).
    appendonly: Literal["yes", "no"] = "no"
    #: ``redis_appendfsync``: the AOF fsync mode (``appendfsync``).
    appendfsync: Literal["always", "everysec", "no"] = "everysec"
    #: ``redis_includes``: extra ``include`` lines.
    includes: tuple[str, ...] = ()
    #: ``redis_requirepass``: the auth password; empty renders no line.
    requirepass: str = ""
    #: ``redis_disabled_commands``: each renders one ``rename-command <cmd> ""``.
    disabled_commands: tuple[str, ...] = ()
    #: ``redis_extra_config``: raw lines appended to the end of the config.
    extra_config: str = ""
    #: ``redis_enablerepo``: RHEL-only -- threads into the RedHat install
    #: request as ``dnf.packages(enable_repos=...)``, omitted when empty (D4).
    enablerepo: str = "epel"

    @field_validator("package", "bind_interface", "logfile", "dbfilename", "dbdir")
    @classmethod
    def _non_empty(cls, value: str | None) -> str | None:
        """An empty package/interface/log/dir is a typo, not "unset"."""
        if value is not None and not value:
            raise ValueError("must be a non-empty string or null")
        return value


@dataclass(frozen=True)
class RedisPlan:
    """One host's resolved configure target, built by the body.

    The role's resolved artifacts are the rendered configuration file plus the
    variables the family's tables and requests read -- the package, the unit
    name, the two modes. The destination is the one shared constant. It
    replaces a per-host plan dict: under a per-host body the plan is a local,
    rendered after ``hv`` resolves and before the request wave is built.
    """

    family: str
    config_content: str
    package: str
    service: str
    dir_mode: str
    conf_mode: str
    enabled: bool
    enable_repos: tuple[str, ...]


# --- pure helpers ------------------------------------------------------------


def render_redis_conf(hv: RedisVars, family: str) -> str:
    """``templates/redis.conf.j2``, pre-rendered control-side (recipe 4).

    The jinja2 import is inside this function (through
    :func:`reemote.roles._render.jinja2_environment`) so that importing
    ``reemote.roles`` stays clean without the ``reemote[templates]`` extra
    (§17.4). The environment reproduces Ansible's whitespace handling
    byte-for-byte (``trim_blocks=True``, ``lstrip_blocks=False``,
    ``keep_trailing_newline=True``, ``StrictUndefined``); the context uses the
    role's original ``redis_*`` names because the bundled template does.
    ``ansible_managed`` is the frozen literal (D1) and ``redis_daemon`` is the
    family's :data:`SERVICES` entry -- what ``include_vars`` filled (D2, D7);
    an undefined :attr:`RedisVars.package` needs no substitution here, the
    template never reads it.
    """
    from ._render import jinja2_environment

    environment = jinja2_environment()
    template = environment.from_string(REDIS_CONF_TEMPLATE)
    return template.render(
        redis_daemon=SERVICES[family],
        redis_port=hv.port,
        redis_bind_interface=hv.bind_interface,
        redis_unixsocket=hv.unixsocket,
        redis_timeout=hv.timeout,
        redis_loglevel=hv.loglevel,
        redis_logfile=hv.logfile,
        redis_databases=hv.databases,
        redis_save=hv.save,
        redis_rdbcompression=hv.rdbcompression,
        redis_dbfilename=hv.dbfilename,
        redis_dbdir=hv.dbdir,
        redis_maxmemory=hv.maxmemory,
        redis_maxmemory_policy=hv.maxmemory_policy,
        redis_maxmemory_samples=hv.maxmemory_samples,
        redis_appendonly=hv.appendonly,
        redis_appendfsync=hv.appendfsync,
        redis_includes=hv.includes,
        redis_requirepass=hv.requirepass,
        redis_disabled_commands=hv.disabled_commands,
        redis_extra_config=hv.extra_config,
    )


def redis_plan(hv: RedisVars, family: str) -> RedisPlan:
    """Freeze the reads the deploy needs: the render and the family's tables.

    Control-side work inside the body, before the request wave is built: the
    Jinja2 template becomes a plain ``str`` (hashable, identical across waves),
    and the ``include_vars``-dispatched package, unit name and modes resolve
    through the per-family tables (D2). ``enable_repos`` is the ``omittable``
    ``redis_enablerepo`` of ``setup-RedHat.yml`` -- empty omits the flag (D4).
    """
    return RedisPlan(
        family=family,
        config_content=render_redis_conf(hv, family),
        package=hv.package if hv.package is not None else PACKAGE_DEFAULTS[family],
        service=SERVICES[family],
        dir_mode=CONF_DIR_MODES[family],
        conf_mode=CONF_MODES[family],
        enabled=hv.enabled,
        enable_repos=(hv.enablerepo,) if hv.enablerepo else (),
    )


# --- the deploy stages --------------------------------------------------------


def configure(plan: RedisPlan) -> Deploy:
    """``tasks/configure.yml`` around ``tasks/setup-<OS>.yml``, per family.

    The plan is entirely static, so this stage is one pure request wave, minus
    the per-request ``when=`` guards the old two-``run()`` shape needed (the
    family guard covers them, rule 7). The one branch is the role's own
    ordering: on Debian the package install starts Redis, so the file tasks
    land **before** the apt task -- e.g. so Redis can start on hosts with IPv6
    disabled; on RedHat ``tasks/main.yml`` configures **after** the install,
    because an RPM replace or backup of a pre-existing config would otherwise
    break idempotence. The package manager is the other family split
    (upstream's generic-``package``/``apt`` pair): ``dnf.packages`` with the
    additive ``enable_repos`` on RedHat (D4), ``apt.packages`` on Ubuntu, under
    the one name "Install Redis". The notifying requests carry the stable
    names :data:`NOTIFY_RESTART` enumerates; the directory, package and
    service tasks carry no ``notify`` in the role, so their names are
    deliberately absent from the set.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        def file_tasks() -> Generator[StageItem, Any]:
            # tasks/configure.yml: file state=directory
            # mode={{ redis_conf_dir_mode }} -- the family's table entry. The
            # redis:redis ownership is the packaging's own end state (D6).
            # files.directory reads the Directory fact, so a converged
            # directory yields no command and -- carrying no notify in the
            # role -- notifies nobody.
            yield op(
                files.directory,
                name="Ensure Redis configuration directory",
                path=CONF_DIR,
                user=CONF_USER,
                group=CONF_GROUP,
                mode=plan.dir_mode,
                sudo=True,
            )
            # The template task (dest=/etc/redis/redis.conf
            # mode={{ redis_conf_mode }}), pre-rendered control-side (recipe
            # 4). Owned redis:redis so the User=redis daemon can read it (D6).
            # files.install's idempotence is content-only: a converged file
            # yields no commands even if its metadata drifted.
            yield op(
                files.install,
                name="Configure Redis",
                content=plan.config_content,
                dest=CONF_PATH,
                user=CONF_USER,
                group=CONF_GROUP,
                mode=plan.conf_mode,
                sudo=True,
            )
            # The paired files.file converges the redis:redis config metadata
            # the template task enforces on every run (D3, D6). It notifies
            # too, because Ansible's template reports a change on
            # owner/group/mode drift as well.
            yield op(
                files.file,
                name="Set Redis configuration attributes",
                path=CONF_PATH,
                user=CONF_USER,
                group=CONF_GROUP,
                mode=plan.conf_mode,
                sudo=True,
            )

        def install_task() -> Generator[StageItem, Any]:
            # tasks/setup-Debian.yml's apt / setup-RedHat.yml's generic
            # package task -- one name, the family's package and manager. The
            # Debian path carries no update_cache, so no apt.update request
            # exists here -- unlike the memcached role's.
            if plan.family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install Redis",
                    packages=(plan.package,),
                    enable_repos=plan.enable_repos,
                    sudo=True,
                )
            else:
                yield op(
                    apt.packages,
                    name="Install Redis",
                    packages=(plan.package,),
                    sudo=True,
                )

        # The role's own ordering: configure before the install on Debian,
        # after it on the other target family (D4).
        if plan.family == "Ubuntu":
            yield from file_tasks()
            yield from install_task()
        else:
            yield from install_task()
            yield from file_tasks()

        # The final service task: state=started enabled={{ redis_enabled }},
        # on the family's unit (``redis-server`` / ``redis``). Both flags are
        # fact-gated (SystemdServiceState / SystemdServiceEnabled), so a
        # running, (correctly) enabled unit yields no commands. It carries no
        # notify in the role -- its name is deliberately not in NOTIFY_RESTART.
        yield op(
            systemd.service,
            name="Ensure Redis is started and enabled",
            service=plan.service,
            running=True,
            enabled=plan.enabled,
            sudo=True,
        )

    return deploy


def handler(notified: frozenset[str], service: str) -> Deploy:
    """``handlers/main.yml``: ``restart redis`` (the role's one handler).

    ``restart_handler`` closes over the notification set the checkpoint read
    produced and branches on ``host.name`` itself, so an unnotified host yields
    nothing and an empty set is the converged no-op. ``restarted=True`` restarts
    a running unit and starts a stopped one -- Ansible's ``state: restarted``,
    which on the first pass (right after the install the service task already
    started) reads as a start -- and the request keeps the factory's default
    name, ``Restart <family unit> (handler)``.
    """
    return restart_handler(notified, service)


# --- the role ----------------------------------------------------------------


def redis(v: VarsSet[RedisVars]) -> Deploy:
    """Install and configure Redis on Ubuntu and RedHat hosts, and run its handler.

    Args:
        v: The role's resolved variables, one :class:`RedisVars` per host
            (``resolve_vars(RedisVars, "redis", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        ImportError: The ``reemote[templates]`` extra is missing. The render
            happens inside the body, while the first request wave is built, so
            the failure arrives at the moment the consumer needs the extra.
            Otherwise the role has no in-body error path -- no barrier to
            misread, no version to gate on -- and bad *variables* are rejected
            earlier, by :func:`~reemote.rolevars.resolve_vars`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # Wave 0: the whole family's task list -- static plan, no fact
        # barriers -- closed by the role's only barrier. The checkpoint must
        # immediately follow the stage it reports on; the handler wave's
        # entries would be invisible to a second checkpoint, and nothing here
        # needs one.
        plan = redis_plan(hv, host.family)
        yield from configure(plan)(host)
        wave_report = yield checkpoint("configure done")

        # Wave 1: the handler, only on the hosts this checkpoint selected.
        notified = changed_hosts(wave_report, NOTIFY_RESTART)
        yield from handler(notified, plan.service)(host)

    return deploy


__all__ = [
    "RedisVars",
    "redis",
]
