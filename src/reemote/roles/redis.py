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
# upstream role resolves names for. Its ``include_vars`` keys on
# ``ansible_facts.os_family`` and ships ``vars/Debian.yml``, ``vars/RedHat.yml``
# and ``vars/Archlinux.yml``, so an Ubuntu host is served by the *Debian* table
# and the Archlinux one is the only branch reemote leaves out (there is no
# pacman module). The Galaxy meta platforms are Fedora, Debian, Ubuntu and
# Archlinux; neither they nor the vars tables mention Alpine, so there is no
# Alpine target here. A host outside the families returns before its first
# ``yield`` and emits no requests, no barriers and no log lines at all. The vars
# split is by OS family *and*, inside the RedHat family, by Enterprise Linux
# release: RHEL 10 retired Redis for Valkey, so one ``fact(LinuxDistribution)``
# barrier reads the major version there and selects the *target* the frozen
# tables below are keyed on (D8).
#
# The stream is two waves and one checkpoint on Ubuntu, three and one checkpoint
# on RedHat:
#
# 0. on RedHat only, the ``fact(LinuxDistribution)`` read that picks the
#    Redis-or-Valkey target, which closes the wave; on Ubuntu nothing is read,
#    so :func:`configure`'s requests land in this wave.
# 1. :func:`configure` -- the package, then the configuration directory, the
#    rendered config install and its metadata companion (both notify), and the
#    started/armed service -- closed by ``checkpoint("configure done")``.
# 2. :func:`handler` -- ``restart redis``, only on the hosts that checkpoint
#    selected. An empty notification set yields no request, the converged no-op
#    Ansible's handler gives for free.
#
# **One fact on RedHat, none on Ubuntu**, and no cache refresh either: the
# role's Debian path carries no ``update_cache``, and only the EL10 package
# rename needs a read at all, so a RedHat deploy has two barriers and an Ubuntu
# one. Both families then run the same request order inside the wave: package,
# directory, config, companion, service. On RedHat that is upstream's own
# sequence -- ``tasks/main.yml`` comments that an RPM install may replace or
# back up a pre-existing config, so the file tasks run **after** the dnf task.
# On Ubuntu it deviates (D9): upstream runs the file tasks **before** the apt
# task so the install's immediate start reads the managed config, but the
# ``redis:redis`` ownership this role converges on (D6) names an account the
# ``redis-tools`` postinst creates, so on a host that has never installed the
# package the pre-install ``chown redis:redis /etc/redis`` fails with
# ``chown: invalid user`` (issue #120). Installing first satisfies the
# ownership unconditionally; the handler restart then moves the daemon from the
# packaged default config onto the rendered one.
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
# * the ``include_vars``/``set_fact`` pair collapses to per-target tables and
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
#   two families the upstream vars tables resolve for. ``redis_enablerepo`` is
#   live only on the RedHat install request -- it threads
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
#   EL10's Valkey packaging is the exception the table records: its directory
#   and file are ``valkey:root``, mode ``0750``/``0640``, which its
#   ``User=valkey``/``Group=valkey`` unit can read. The owner is itself a
#   package artifact -- the account ships with the install -- which is what
#   forces the install ahead of the ownership requests (D9).
# * type gates move to :class:`RedisVars` (D5): a wrongly typed variable is a
#   pydantic rejection at ``resolve_vars`` time, before any host is contacted,
#   not a render-time surprise. Pydantic's lax mode still coerces a numeric
#   string (``"6380"``) into an :class:`int` field -- the repo-wide convention
#   (memcached's :attr:`~reemote.roles.memcached.MemcachedVars.port` behaves
#   the same) -- and the render is identical either way.
# * the single bundled template keeps one Jinja2 context across families (D7):
#   ``{{ redis_daemon }}`` in the ``pidfile`` line renders from the target's
#   :data:`SERVICES` entry, exactly as the ``include_vars`` filled it, so Ubuntu
#   keeps ``redis-server.pid`` and RedHat ``redis.pid``, while the directory
#   comes from :data:`PIDFILE_DIRS` -- ``/run/valkey`` on the EL10 Valkey target,
#   which is that unit's own ``RuntimeDirectory``.
# * the RedHat arm dispatches by Enterprise Linux release, which the upstream
#   role never did (D8): RHEL 10 and its rebuilds replaced Redis with Valkey and
#   ship no ``redis`` package anywhere -- ``dnf install redis`` there fails with
#   ``Unable to find a match: redis``, while ``valkey`` resolves from AppStream.
#   The Redis name therefore stays the EL9-and-below answer, and from
#   :data:`VALKEY_MIN_MAJOR` up the target is :data:`VALKEY_TARGET`: package and
#   unit ``valkey``, ``/etc/valkey/valkey.conf``, and the log, pidfile and data
#   paths the RPM's unit and tmpfiles.d entry create. The fork kept Redis'
#   configuration grammar, so the one bundled template still renders the file.
#   The dispatch costs the role its barrier-free shape -- a major version is not
#   derivable from ``host.family``, so it rides the ``LinuxDistribution`` read
#   above -- and :attr:`RedisVars.enablerepo`'s default becomes a table too:
#   ``epel`` on EL9, nothing on EL10, where a repository id the host has not
#   configured fails the whole transaction outright.
# * the Debian path installs **before** configuring, which upstream did not
#   do (D9): ``tasks/main.yml`` includes ``configure.yml`` ahead of
#   ``setup-Debian.yml`` so the install's immediate daemon start reads the
#   managed config -- safe upstream only because its file tasks leave the
#   ownership at the implicit ``root:root``. D6 swaps that ownership to
#   ``redis:redis``, whose account ``redis-tools``' postinst creates
#   (``adduser --system redis``), so upstream's order asks the role to chown to
#   a user that does not exist yet on a never-installed host: the sweep's
#   ``chown: invalid user: 'redis:redis'`` on a fresh Ubuntu 26.04 (issue
#   #120). The RedHat ordering satisfies D6 unconditionally -- after the apt
#   task the account, the re-owned directory and the ``dpkg-statoverride``
#   ``640 redis:redis`` conffile are all in place, and the role's file tasks
#   converge on top of them. The cost is upstream's, not the operator's: on a
#   first install the daemon starts once against the packaged default config
#   and the handler restart moves it to the rendered one.
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint, fact

# --- role constants (defaults/main.yml + vars/<OS>.yml, both target families) --

#: The families the role runs on -- two of the three ``os_family`` values the
#: upstream ``include_vars`` dispatches a table for (``vars/Debian.yml`` is what
#: an Ubuntu host resolves to, ``vars/RedHat.yml`` the Enterprise Linux one).
#: ``vars/Archlinux.yml`` is the third, and reemote ships no pacman. Anything
#: else returns before its first ``yield`` and emits no requests, no barriers and
#: no log lines at all.
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")

#: The Enterprise Linux major version from which the RedHat family's Redis
#: package is replaced by Valkey. RHEL 10 (and its rebuilds) retired Redis: on
#: EL10 ``dnf`` resolves ``redis`` nowhere -- not in AppStream, not in BaseOS,
#: not through EPEL -- while ``valkey`` is the distribution's own
#: Redis-compatible key-value server, in AppStream. The fork keeps the Redis
#: configuration grammar, so the one bundled template still renders the file;
#: only the names and paths below move.
VALKEY_MIN_MAJOR = 10

#: The key the tables below are dispatched on: a *target*, which is the family
#: name for the two families upstream ships vars files for, and ``"Valkey"``
#: for the RedHat hosts whose release replaced Redis. :func:`redis_target`
#: derives it from the family plus the :func:`RedisPlan`'s gathered major.
VALKEY_TARGET = "Valkey"

#: ``vars/<OS>.yml``'s ``__redis_package`` per target -- what the ``set_fact``
#: task copies into ``redis_package`` when the user has not defined it. It
#: becomes :attr:`RedisVars.package`'s ``None`` substitution (D2).
PACKAGE_DEFAULTS: dict[str, str] = {
    "Ubuntu": "redis-server",
    "RedHat": "redis",
    VALKEY_TARGET: "valkey",
}

#: ``vars/<OS>.yml``'s ``redis_daemon`` per target: on Debian the unit is named
#: after the package, on RedHat after the tarball (and after Valkey itself on
#: EL10). The service task, the ``restart redis`` handler and the template's
#: ``pidfile`` line act on it (D7).
SERVICES: dict[str, str] = {
    "Ubuntu": "redis-server",
    "RedHat": "redis",
    VALKEY_TARGET: "valkey",
}

#: The configuration directory and the file inside it, per target: ``/etc/redis
#: /redis.conf`` on both Redis targets (``redis_conf_path`` in *both* upstream
#: vars files, which neither family overrides), ``/etc/valkey/valkey.conf`` on
#: EL10, which is where the Valkey RPM ships and reads its configuration. The
#: directory task takes :data:`CONF_DIRS`, the two file tasks
#: :data:`CONF_PATHS`.
CONF_DIRS: dict[str, str] = {
    "Ubuntu": "/etc/redis",
    "RedHat": "/etc/redis",
    VALKEY_TARGET: "/etc/valkey",
}
CONF_PATHS: dict[str, str] = {
    "Ubuntu": "/etc/redis/redis.conf",
    "RedHat": "/etc/redis/redis.conf",
    VALKEY_TARGET: "/etc/valkey/valkey.conf",
}

#: ``vars/<OS>.yml``'s ``redis_conf_dir_mode`` / ``redis_conf_mode`` per
#: target: the setgid ``02770`` directory and ``0640`` config Debian expects,
#: the plain ``0750`` directory and world-readable ``0644`` config RedHat
#: ships. EL10's Valkey packaging owns its ``0750`` directory ``0640`` file,
#: which is what the daemon's own ``User=valkey`` needs and so what the role
#: converges on.
CONF_DIR_MODES: dict[str, str] = {
    "Ubuntu": "02770",
    "RedHat": "0750",
    VALKEY_TARGET: "0750",
}
CONF_MODES: dict[str, str] = {
    "Ubuntu": "0640",
    "RedHat": "0644",
    VALKEY_TARGET: "0640",
}

#: The owner and group of the directory and the config file on every target:
#: the packaged unit's ``User=``/``Group=`` (``redis`` on both Redis targets,
#: ``valkey`` on EL10), so the daemon can read its config (D6 -- the template
#: task's implicit ``root:root`` would leave a ``0640`` file the service cannot
#: open on Debian). EL10's packaging keeps its ``root`` group on both the
#: directory and the file -- ``valkey:root`` is what tmpfiles.d and the RPM
#: itself set, and the owner bit alone already grants the daemon access.
CONF_USERS: dict[str, str] = {
    "Ubuntu": "redis",
    "RedHat": "redis",
    VALKEY_TARGET: "valkey",
}
CONF_GROUPS: dict[str, str] = {
    "Ubuntu": "redis",
    "RedHat": "redis",
    VALKEY_TARGET: "root",
}

#: The directory half of the template's ``pidfile`` line per target: upstream's
#: literal ``/var/run/redis`` for the Redis targets (the ``{% raw %}{{ redis_daemon
#: }}{% endraw %}`` suffix keeps Ubuntu's ``redis-server.pid`` and RedHat's
#: ``redis.pid`` byte-for-byte), while EL10's Valkey unit publishes
#: ``RuntimeDirectory=valkey`` and its shipped config names
#: ``/run/valkey/valkey.pid``.
PIDFILE_DIRS: dict[str, str] = {
    "Ubuntu": "/var/run/redis",
    "RedHat": "/var/run/redis",
    VALKEY_TARGET: "/run/valkey",
}

#: :attr:`RedisVars.logfile`'s and :attr:`RedisVars.dbdir`'s ``None``
#: substitution per target (D2): the two paths the packaging creates for its
#: own daemon, which on EL10 carry the product's name. Rendering a Redis log
#: or data path on a Valkey host would leave the daemon unable to open its log
#: file (or ``chdir``) and exit, so these are table entries, not one literal.
LOGFILE_DEFAULTS: dict[str, str] = {
    "Ubuntu": "/var/log/redis/redis-server.log",
    "RedHat": "/var/log/redis/redis-server.log",
    VALKEY_TARGET: "/var/log/valkey/valkey.log",
}
DBDIR_DEFAULTS: dict[str, str] = {
    "Ubuntu": "/var/lib/redis",
    "RedHat": "/var/lib/redis",
    VALKEY_TARGET: "/var/lib/valkey",
}

#: :attr:`RedisVars.enablerepo`'s ``None`` substitution per target: upstream's
#: literal ``epel`` on EL9 -- where the EPEL repository is the documented place
#: to look for a newer Redis -- and empty on the other two. The Valkey arm
#: needs no extra repository (the package is in AppStream) and
#: ``dnf`` rejects the *whole* transaction with ``Error: Unknown repo:
#: 'epel'`` on an EL10 host that has not installed ``epel-release``, so
#: passing the flag there would break a working install.
ENABLEREPO_DEFAULTS: dict[str, str] = {
    "Ubuntu": "",
    "RedHat": "epel",
    VALKEY_TARGET: "",
}

#: ``templates/redis.conf.j2``, verbatim except the frozen ``ansible_managed``
#: header (D1) and the ``pidfile`` line's directory, which is the one place the
#: EL10 Valkey layout differs from Redis' (D8). Rendered control-side by
#: :func:`render_redis_conf` with Ansible's whitespace defaults. The ``{% if %}``
#: guards and the ``{% for %}`` loops are why this role needs Jinja2 where a flat
#: config would take an f-string (the memcached/nginx precedent for the
#: environment, php for not).
REDIS_CONF_TEMPLATE = """\
# Ansible managed

daemonize yes
pidfile {{ redis_pidfile_dir }}/{{ redis_daemon }}.pid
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
    #: ``redis_logfile``: the daemon log file (``logfile``). ``None`` means
    #: "not defined" -- the target's :data:`LOGFILE_DEFAULTS` entry applies, so
    #: an EL10 host logs where its Valkey daemon can write (D2, D8).
    logfile: str | None = None
    #: ``redis_databases``: the database count (``databases``).
    databases: int = 16
    #: ``redis_save``: snapshot rules, one ``<seconds> <writes>`` string each
    #: (``save`` lines); an empty tuple disables persistence.
    save: tuple[str, ...] = ("900 1", "300 10", "60 10000")
    #: ``redis_rdbcompression``: the ``rdbcompression`` yes/no flag.
    rdbcompression: Literal["yes", "no"] = "yes"
    #: ``redis_dbfilename``: the RDB basename (``dbfilename``).
    dbfilename: str = "dump.rdb"
    #: ``redis_dbdir``: the data directory (``dir``). ``None`` means "not
    #: defined" -- the target's :data:`DBDIR_DEFAULTS` entry applies (D2, D8).
    dbdir: str | None = None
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
    #: ``None`` means "not defined" -- the target's :data:`ENABLEREPO_DEFAULTS`
    #: entry applies, which is ``epel`` on EL9 and nothing on EL10, where the
    #: Valkey package is in AppStream and an unconfigured repository id fails
    #: the transaction outright (D8).
    enablerepo: str | None = None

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
    variables the target's tables and requests read -- the package, the unit
    name, the two paths, the owner pair and the two modes. It replaces a
    per-host plan dict: under a per-host body the plan is a local, rendered
    after ``hv`` resolves and before the request wave is built.

    :attr:`family` is the inventory family, which decides the package manager
    and the task order; :attr:`target` is the table key the release resolved to
    (the family name, or ``"Valkey"`` on EL10) and decides everything else.
    """

    family: str
    target: str
    config_content: str
    package: str
    service: str
    conf_dir: str
    conf_path: str
    conf_user: str
    conf_group: str
    dir_mode: str
    conf_mode: str
    enabled: bool
    enable_repos: tuple[str, ...]


# --- pure helpers ------------------------------------------------------------


def render_redis_conf(hv: RedisVars, target: str) -> str:
    """``templates/redis.conf.j2``, pre-rendered control-side (recipe 4).

    The jinja2 import is inside this function (through
    :func:`reemote.roles._render.jinja2_environment`) so that importing
    ``reemote.roles`` stays clean without the ``reemote[templates]`` extra
    (§17.4). The environment reproduces Ansible's whitespace handling
    byte-for-byte (``trim_blocks=True``, ``lstrip_blocks=False``,
    ``keep_trailing_newline=True``, ``StrictUndefined``); the context uses the
    role's original ``redis_*`` names because the bundled template does.
    ``ansible_managed`` is the frozen literal (D1) and the three paths the
    packaging owns -- ``redis_daemon`` from :data:`SERVICES`, the ``pidfile``
    directory from :data:`PIDFILE_DIRS`, plus the log and data directories the
    operator left undefined (D2, D7, D8) -- come from the target's table entry,
    exactly as ``include_vars`` filled them. An undefined
    :attr:`RedisVars.package` needs no substitution here, the template never
    reads it.
    """
    from ._render import jinja2_environment

    environment = jinja2_environment()
    template = environment.from_string(REDIS_CONF_TEMPLATE)
    return template.render(
        redis_daemon=SERVICES[target],
        redis_pidfile_dir=PIDFILE_DIRS[target],
        redis_port=hv.port,
        redis_bind_interface=hv.bind_interface,
        redis_unixsocket=hv.unixsocket,
        redis_timeout=hv.timeout,
        redis_loglevel=hv.loglevel,
        redis_logfile=(
            hv.logfile if hv.logfile is not None else LOGFILE_DEFAULTS[target]
        ),
        redis_databases=hv.databases,
        redis_save=hv.save,
        redis_rdbcompression=hv.rdbcompression,
        redis_dbfilename=hv.dbfilename,
        redis_dbdir=(hv.dbdir if hv.dbdir is not None else DBDIR_DEFAULTS[target]),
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


def release_major(info: dict[str, Any]) -> int:
    """The numeric major version of a :func:`LinuxDistribution` read.

    The fact's ``major`` arrives as an int or a string depending on where it was
    read, so both normalize here (the java precedent). A missing or non-numeric
    version is a hard error: the Redis/Valkey dispatch cannot be decided without
    it, and guessing would install a package the release does not ship (D8).
    """
    try:
        return int(info["major"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"cannot read the major version from the distribution facts "
            f"(major={info.get('major')!r}); the RedHat arm needs it to choose "
            "between the Redis and Valkey packages"
        ) from exc


def redis_target(family: str, info: dict[str, Any] | None = None) -> str:
    """The table key one host's names, paths and modes are looked up under (D8).

    A family name is its own key on Ubuntu -- upstream has no ``vars/Ubuntu.yml``,
    an Ubuntu host lands on ``vars/Debian.yml`` through its ``os_family`` -- and
    so on RedHat below :data:`VALKEY_MIN_MAJOR`. From that release up the RedHat
    arm's key is :data:`VALKEY_TARGET`, because RHEL 10 replaced Redis with
    Valkey and no repository resolves the name ``redis`` any more.

    Raises:
        ValueError: A RedHat host with no distribution read -- the barrier was
            skipped, so the release cannot be decided -- or a read that reports
            a different family, which means the inventory is wrong. Neither can
            be papered over: both turn an install into a package the host cannot
            get.
    """
    if family != "RedHat":
        return family
    if info is None:
        raise ValueError(
            "the RedHat arm needs the LinuxDistribution facts to choose between "
            "the Redis and Valkey packages -- read them with "
            "fact(LinuxDistribution) and pass them to redis_plan"
        )
    reported = info.get("family")
    if reported not in (None, "RedHat"):
        raise ValueError(
            f"this role targets the RedHat family; the host reports "
            f"{info.get('name')!r} (family {reported!r}) -- check the inventory "
            "family"
        )
    return VALKEY_TARGET if release_major(info) >= VALKEY_MIN_MAJOR else "RedHat"


def redis_plan(hv: RedisVars, family: str, info: dict[str, Any] | None = None) -> RedisPlan:
    """Freeze the reads the deploy needs: the render and the target's tables.

    Control-side work inside the body, after the ``LinuxDistribution`` barrier
    and before the request wave is built: the Jinja2 template becomes a plain
    ``str`` (hashable, identical across waves), the target resolves from the
    declared family plus the gathered EL major version, and the
    ``include_vars``-dispatched package, unit name, paths, owner pair and modes
    come out of that target's table entries (D2, D8). ``enable_repos`` is the
    ``omittable`` ``redis_enablerepo`` of ``setup-RedHat.yml`` -- the target's
    default when the operator left it undefined, and empty omits the flag (D4,
    D8). An off-target host never gets here; the body's guard returns first.
    """
    target = redis_target(family, info)
    enablerepo = (
        hv.enablerepo if hv.enablerepo is not None else ENABLEREPO_DEFAULTS[target]
    )
    return RedisPlan(
        family=family,
        target=target,
        config_content=render_redis_conf(hv, target),
        package=hv.package if hv.package is not None else PACKAGE_DEFAULTS[target],
        service=SERVICES[target],
        conf_dir=CONF_DIRS[target],
        conf_path=CONF_PATHS[target],
        conf_user=CONF_USERS[target],
        conf_group=CONF_GROUPS[target],
        dir_mode=CONF_DIR_MODES[target],
        conf_mode=CONF_MODES[target],
        enabled=hv.enabled,
        enable_repos=(enablerepo,) if enablerepo else (),
    )


# --- the deploy stages --------------------------------------------------------


def configure(plan: RedisPlan) -> Deploy:
    """``tasks/configure.yml`` around ``tasks/setup-<OS>.yml``, per family.

    The plan is entirely static by the time this stage runs (the target resolved
    behind the body's barrier), so it is one pure request wave, minus
    the per-request ``when=`` guards the old two-``run()`` shape needed (the
    family guard covers them, rule 7). One order on both families -- package,
    directory, config, companion, service: upstream's own RedHat sequence,
    because an RPM replace or backup of a pre-existing config would otherwise
    break idempotence, and the safe Debian sequence too, because the
    ``redis:redis`` ownership the file tasks converge on (D6) names an account
    the package's postinst creates (D9). The package manager is the other
    family split (upstream's generic-``package``/``apt`` pair):
    ``dnf.packages`` with the additive ``enable_repos`` on RedHat (D4),
    ``apt.packages`` on Ubuntu, under the one name "Install Redis". The
    notifying requests carry the stable names :data:`NOTIFY_RESTART` enumerates;
    the directory, package and service tasks carry no ``notify`` in the role, so
    their names are deliberately absent from the set.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        def file_tasks() -> Generator[StageItem, Any]:
            # tasks/configure.yml: file state=directory
            # mode={{ redis_conf_dir_mode }} -- the target's table entry. The
            # redis:redis (EL10: valkey:root) ownership is the packaging's own
            # end state (D6, D8). files.directory reads the Directory fact, so a
            # converged directory yields no command and -- carrying no notify in
            # the role -- notifies nobody.
            yield op(
                files.directory,
                name="Ensure Redis configuration directory",
                path=plan.conf_dir,
                user=plan.conf_user,
                group=plan.conf_group,
                mode=plan.dir_mode,
                sudo=True,
            )
            # The template task (dest={{ redis_conf_path }},
            # mode={{ redis_conf_mode }}), pre-rendered control-side (recipe
            # 4). Owned by the daemon's user so it can read the file (D6).
            # files.install's idempotence is content-only: a converged file
            # yields no commands even if its metadata drifted.
            yield op(
                files.install,
                name="Configure Redis",
                content=plan.config_content,
                dest=plan.conf_path,
                user=plan.conf_user,
                group=plan.conf_group,
                mode=plan.conf_mode,
                sudo=True,
            )
            # The paired files.file converges the owner, group and mode the
            # template task enforces on every run (D3, D6). It notifies too,
            # because Ansible's template reports a change on owner/group/mode
            # drift as well.
            yield op(
                files.file,
                name="Set Redis configuration attributes",
                path=plan.conf_path,
                user=plan.conf_user,
                group=plan.conf_group,
                mode=plan.conf_mode,
                sudo=True,
            )

        def install_task() -> Generator[StageItem, Any]:
            # tasks/setup-Debian.yml's apt / setup-RedHat.yml's generic
            # package task -- one name, the target's package and the family's
            # manager. On EL10 the same request installs Valkey (D8). The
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

        # One order for both families: the install first, then the file tasks
        # (D9) -- on Ubuntu because the owned-by account is the package's (the
        # pre-install ``chown redis:redis`` fails with ``invalid user`` on a
        # host that never had it), on RedHat because an RPM install may replace
        # or back up a pre-existing config (D4).
        yield from install_task()
        yield from file_tasks()

        # The final service task: state=started enabled={{ redis_enabled }},
        # on the target's unit (``redis-server`` / ``redis`` / ``valkey``). Both
        # flags are fact-gated (SystemdServiceState / SystemdServiceEnabled), so
        # a running, (correctly) enabled unit yields no commands. It carries no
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
            Otherwise the role has no in-body error path -- beyond the RedHat
            ``LinuxDistribution`` read, whose major version must be readable and
            whose family must agree with the inventory (D8) -- and bad
            *variables* are rejected earlier, by
            :func:`~reemote.rolevars.resolve_vars`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # Wave 0: on RedHat only, the release read that decides whether this is
        # a Redis or a Valkey host (D8) -- the role's one fact, and the barrier
        # that closes the wave it leads. Ubuntu needs no read: its names are the
        # vars table entries the role shipped.
        info: dict[str, Any] | None = None
        if host.family == "RedHat":
            info = yield fact(LinuxDistribution)

        # Then the whole family's task list -- the plan is static once the target
        # resolved -- closed by the role's only barrier. The checkpoint must
        # immediately follow the stage it reports on; the handler wave's entries
        # would be invisible to a second checkpoint, and nothing here needs one.
        plan = redis_plan(hv, host.family, info)
        yield from configure(plan)(host)
        wave_report = yield checkpoint("configure done")

        # The last wave: the handler, only on the hosts this checkpoint selected.
        notified = changed_hosts(wave_report, NOTIFY_RESTART)
        yield from handler(notified, plan.service)(host)

    return deploy


__all__ = [
    "RedisVars",
    "redis",
]
