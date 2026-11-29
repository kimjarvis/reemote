# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Munin-node role (migrated from ``geerlingguy.munin-node``).
#
# Installs the munin-node monitoring endpoint on Ubuntu and RedHat hosts, writes
# the two configuration files the role templates -- ``/etc/munin/munin-node.conf``
# and ``/etc/munin/plugin-conf.d/zzz-ansible.conf`` -- installs or downloads the
# extra plugins the inventory lists, links the plugins to enable into
# ``/etc/munin/plugins``, and starts and enables the service. A configuration or
# plugin change queues the role's one handler, ``restart munin-node``.
# :func:`munin_node` is the whole task list, and :class:`MuninNodeVars` is
# ``defaults/main.yml``, bound from the inventory entry's ``munin_node`` role
# mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` families -- the two the role
# ships tasks and ``vars/`` files for, and the two in its CI matrix
# (``ubuntu2404``, ``rockylinux10``). ``meta/main.yml`` lists only Debian and
# Ubuntu, but the ``yum``/EPEL task, ``vars/RedHat.yml`` and the README's
# "RedHat/CentOS or Debian/Ubuntu" carry that family. No Alpine support exists
# upstream, so none is offered here. The role's ``include_vars`` OS dispatch
# collapses to the two frozen constant tables below, selected by the body's
# ``host.family``.
#
# The stream is two waves on a fresh host and one on a converged host (design
# doc section 5):
#
# 0. :func:`install`, :func:`configure` and :func:`start` -- the package, the two
#    rendered files (each with its metadata companion), the extra plugin
#    installs and downloads, the plugin symlinks, the service state -- closed by
#    ``checkpoint("configure done")``.
# 1. :func:`handler` -- ``Restart munin-node (handler)``, only on the hosts the
#    checkpoint selected. The wave vanishes entirely once nothing changes.
#
# There is no :func:`~reemote.stages.fact`, :func:`~reemote.stages.act` or
# :func:`~reemote.stages.control` barrier: the only read the play took between
# tasks was ``include_vars``, which froze to constants, so the whole task list is
# one request wave.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1 -- the host-family guard is the body's opening ``if``, not a ``when:`` on
#   every task: a host outside the two target families returns before its first
#   ``yield``, so it emits no requests and no log lines at all.
# * D2 -- the plugin configuration lands at ``plugin-conf.d/zzz-ansible.conf``,
#   the destination the task actually writes. The README documents
#   ``plugin-conf.d/ansible.conf``; the task wins, and the ``zzz-`` name is what
#   makes the file sort last when munin merges the ``plugin-conf.d`` fragments.
# * D3 -- each content write is followed by a ``files.file`` metadata companion.
#   ``files.install``/``files.download`` are idempotent on *content* only, while
#   Ansible's ``template``/``copy``/``get_url`` enforce owner, group and mode on
#   every run and report ``changed`` (and so notify) on metadata drift. The
#   companion restores both the enforcement and the notification.
# * D4 -- ``vars/Debian.yml`` and ``vars/RedHat.yml`` become the frozen
#   :data:`LOG_BY_FAMILY` and :data:`PID_BY_FAMILY` tables. Because ``include_vars``
#   sat below play and extra variables in Ansible's precedence, a host may still
#   override them: :attr:`MuninNodeVars.log` and :attr:`MuninNodeVars.pid` are
#   optional fields that win over the family default when set.
# * D5 -- ``copy: src=`` named a file under the role's own ``files/`` directory.
#   A library role has no such directory, so :attr:`MuninPlugin.src` is a
#   *controller-side path* the body reads while it builds the plan (the logstash
#   SSL-pair precedent). A missing file therefore raises ``FileNotFoundError``
#   before any host is contacted, not mid-deploy.
# * D6 -- ``item.plugin | default(item.name)`` fires only when ``plugin`` is
#   *undefined*, so an explicit empty string would have linked against the
#   plugin directory itself. An empty :attr:`MuninPlugin.plugin` is rejected by
#   pydantic instead, so that reading cannot be hit.
# * D7 -- the two loops over ``munin_node_install_plugins`` stay two passes: the
#   role ran its ``copy`` task over every item with a ``src`` and only then its
#   ``get_url`` task over every item with a ``remote_src``, so a mixed list
#   installs all local plugins before any downloaded one. The order is kept.
# * D8 -- the two path variables were ``munin_plugin_src_path`` and
#   ``munin_plugin_dest_path`` upstream, the only pair in the role that dropped
#   ``node`` from the prefix. Inside the ``munin_node`` role mapping every key is
#   bare, so they are :attr:`MuninNodeVars.plugin_src_path` and
#   :attr:`MuninNodeVars.plugin_dest_path`.
# * D9 -- both paths are concatenated, not joined: the defaults carry the
#   trailing slash and a custom value must too, exactly as the ``when:``-loop
#   task strings had it.
# * D10 -- the role never installs EPEL, it assumes it (the README points at
#   ``geerlingguy.repo-epel``). ``dnf.packages(enable_repos=("epel",))`` is the
#   additive ``enablerepo=`` spelling, and a caller that needs the release
#   package composes the shipped :func:`~reemote.roles.repo_epel` role first.
# * D11 -- an empty :attr:`MuninNodeVars.config` still writes a 0-byte
#   ``zzz-ansible.conf``, because the ``template`` task ran unconditionally and
#   the template renders to nothing for an empty mapping.
# * D12 -- the handler is unconditional on the notified hosts: ``restarted``
#   always reports changed, faithful to Ansible's ``service: state=restarted``.
#   The molecule ``pre_tasks`` (the apt cache refresh and the ``netcat``/``nc``
#   test packages) are test scaffolding, not role behaviour, and are not
#   migrated.
# """

from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint

# --- role constants (defaults/main.yml + vars/<OS>.yml, both target families) ---

#: The package, the service unit and the ``vars/`` files all name one thing.
SERVICE = "munin-node"

#: ``yum: enablerepo=epel`` -- the additive repo scope (D10).
EPEL_REPO = "epel"

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``vars/Debian.yml`` and ``vars/RedHat.yml``, frozen to the two target
#: families (D4). reemote's inventory declares a Debian host as ``"Ubuntu"``,
#: so the ``Debian`` file is that key's entry.
LOG_BY_FAMILY: dict[str, str] = {
    "Ubuntu": "/var/log/munin/munin-node.log",
    "RedHat": "/var/log/munin-node/munin-node.log",
}
PID_BY_FAMILY: dict[str, str] = {
    "Ubuntu": "/var/run/munin/munin-node.pid",
    "RedHat": "/var/run/munin/munin-node.pid",
}

#: The two ``template`` tasks' destinations and their ``mode: 0644`` owner
#: root/group root pair; the ``copy``/``get_url`` tasks' ``mode: 0755``.
CONF_PATH = "/etc/munin/munin-node.conf"
PLUGIN_CONF_PATH = "/etc/munin/plugin-conf.d/zzz-ansible.conf"
CONF_MODE = "0644"
PLUGIN_MODE = "0755"
ROOT = "root"

# --- request names (the notification channel, D3) ----------------------------

#: ``Copy munin-node configuration.`` and its metadata companion.
CONF_INSTALL = "Copy munin-node configuration"
CONF_ATTRIBUTES = "Set munin-node configuration attributes"
#: ``Generate plugin configuration.`` and its metadata companion.
PLUGIN_CONF_INSTALL = "Generate plugin configuration"
PLUGIN_CONF_ATTRIBUTES = "Set plugin configuration attributes"
#: ``Ensure munin-node is running.`` carries no ``notify``, so this name is
#: deliberately absent from :func:`notifying_names`.
SERVICE_NAME = "Ensure munin-node is running"


def local_plugin_names(basename: str) -> tuple[str, str]:
    """The two request names of one ``copy:`` plugin item (D3, D7)."""
    return (
        f"Install extra plugin {basename}",
        f"Set extra plugin {basename} attributes",
    )


def remote_plugin_names(basename: str) -> tuple[str, str]:
    """The two request names of one ``get_url:`` plugin item (D3, D7)."""
    return (
        f"Install extra remote plugin {basename}",
        f"Set extra remote plugin {basename} attributes",
    )


def plugin_link_name(name: str) -> str:
    """The request name of one ``file: state=link`` plugin item."""
    return f"Enable additional plugin {name}"


#: ``templates/munin-node.conf.j2``, verbatim. Rendered control-side by
#: :func:`render_munin_node_conf`; only built-in Jinja2 constructs are used, so
#: the plain :func:`~reemote.roles._render.jinja2_environment` with Ansible's
#: whitespace defaults reproduces the role's bytes (proven against ansible-core
#: in ``dist/mn_ansible.txt``). A raw string keeps every ``ignore_file`` regexp
#: intact, and the closing quote sits on its own line so the file's single
#: trailing newline is the template's last character.
MUNIN_NODE_CONF_TEMPLATE = r"""#
# Example config-file for munin-node
#

log_level 4
log_file {{ munin_node_log }}
pid_file {{ munin_node_pid }}

background 1
setsid 1

user root
group root

# This is the timeout for the whole transaction.
# Units are in sec. Default is 15 min
# global_timeout 900

# This is the timeout for each plugin.
# Units are in sec. Default is 1 min
# timeout 60

# Regexps for files to ignore
ignore_file [\#~]$
ignore_file DEADJOE$
ignore_file \.bak$
ignore_file %$
ignore_file \.dpkg-(tmp|new|old|dist)$
ignore_file \.rpm(save|new)$
ignore_file \.pod$

# Set this if the client doesn't report the correct hostname when
# telnetting to localhost, port 4949
{% if munin_node_host_name %}
host_name {{ munin_node_host_name }}
{% endif %}

# A list of addresses that are allowed to connect.  This must be a
# regular expression, since Net::Server does not understand CIDR-style
# network notation unless the perl module Net::CIDR is installed.  You
# may repeat the allow line as many times as you'd like

{% for allowed_ip in munin_node_allowed_ips %}
allow {{ allowed_ip }}
{% endfor %}

# If you have installed the Net::CIDR perl module, you can use one or more
# cidr_allow and cidr_deny address/mask patterns.  A connecting client must
# match any cidr_allow, and not match any cidr_deny.  Note that a netmask
# *must* be provided, even if it's /32
#
# Example:
#
# cidr_allow 127.0.0.1/32
# cidr_allow 192.0.2.0/24
# cidr_deny  192.0.2.42/32
{% for allowed_cidr in munin_node_allowed_cidrs %}
cidr_allow {{ allowed_cidr }}
{% endfor %}
{% for denied_cidr in munin_node_denied_cidrs %}
cidr_deny {{ denied_cidr }}
{% endfor %}

# Which address to bind to;
host {{ munin_node_bind_host }}

# And which port
port {{ munin_node_bind_port }}
"""

#: ``templates/plugin-conf.j2``, verbatim. An empty ``munin_node_config``
#: renders to nothing at all (D11).
PLUGIN_CONF_TEMPLATE = r"""{% for section,directives in munin_node_config.items() | list %}
[{{section}}]
{% for name,val in directives.items() | list %}
{{ name }} {{ val }}
{% endfor %}

{% endfor %}
"""


# --- variables ---------------------------------------------------------------


class MuninPlugin(BaseModel):
    """One ``munin_node_plugins`` list item: the link to create.

    ``name`` is the plugin's name under ``/etc/munin/plugins``; ``plugin`` is
    the plugin it links to in ``/usr/share/munin/plugins`` when the two differ
    (the ``if_eth0`` -> ``if_`` case the README documents).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``item.name``: the symlink's basename, and the plugin name when
    #: :attr:`plugin` is unset.
    name: str
    #: ``item.plugin``: the source plugin's basename. ``None`` means
    #: "not defined" -- Jinja2's ``default(item.name)`` -- so the link points at
    #: ``name`` itself.
    plugin: str | None = None

    @field_validator("name", "plugin")
    @classmethod
    def _non_empty(cls, value: str | None) -> str | None:
        """An empty plugin name is a typo; ``plugin: ''`` is rejected (D6)."""
        if value is not None and not value:
            raise ValueError("must be a non-empty string or null")
        return value


class MuninInstallPlugin(BaseModel):
    """One ``munin_node_install_plugins`` list item: the plugin to install.

    Exactly the two keys the role's two loop tasks read. An item may carry
    both, and then both tasks run -- the local copy first (D7) -- landing two
    files with different basenames, upstream behaviour kept verbatim.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``item.src``: a controller-side path the body reads (D5). Its basename
    #: becomes the installed file's name.
    src: str | None = None
    #: ``item.remote_src``: an ``http(s)`` URL fetched control-side by
    #: ``files.download``. Its basename becomes the installed file's name.
    remote_src: str | None = None

    @field_validator("src", "remote_src")
    @classmethod
    def _non_empty(cls, value: str | None) -> str | None:
        """An empty source is a typo, not "unset"."""
        if value is not None and not value:
            raise ValueError("must be a non-empty string or null")
        return value

    @model_validator(mode="after")
    def _one_source(self) -> "MuninInstallPlugin":
        """One item with neither key would install nothing but still be read.

        Upstream such an item was skipped twice, by the two ``when:`` guards;
        stating the requirement here turns a silently inert list entry into a
        ``ValidationError`` at :func:`~reemote.rolevars.resolve_vars` time.
        """
        if self.src is None and self.remote_src is None:
            raise ValueError("one of src or remote_src must be set")
        return self


class MuninNodeVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``munin_node`` role mapping, so ``bind_port`` there sets
    :attr:`bind_port`. The only renaming beyond the prefix drop is documented at
    :attr:`plugin_src_path` (D8). :attr:`log` and :attr:`pid` have no
    ``defaults/main.yml`` entry at all -- they come from ``vars/<OS>.yml`` -- so
    ``None`` (not defined) makes the render substitute the family's table entry
    and an explicit key wins over it, exactly as a play variable won over
    ``include_vars`` (D4).

    The model is frozen, so every sequence is a ``tuple`` (never a ``list``) and
    a value that reaches :func:`~reemote.core.op` hashes (design doc section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``munin_node_bind_host``: the address the node listens on. ``"*"`` (the
    #: default) binds every interface, which only makes sense together with an
    #: ``allow`` list that restricts the master.
    bind_host: str = "*"
    #: ``munin_node_bind_port``: the listen port. A number is accepted and
    #: rendered as its digits, so both spellings produce the same ``port`` line.
    bind_port: str = "4949"
    #: ``munin_node_host_name``: the name the node reports. Empty (the default)
    #: renders no ``host_name`` line at all.
    host_name: str = ""
    #: ``munin_node_allowed_ips``: regexps, one ``allow`` line each -- the only
    #: access control munin understands without the ``Net::CIDR`` perl module.
    allowed_ips: tuple[str, ...] = (r"^127\.0\.0\.1$", r"^::1$")
    #: ``munin_node_allowed_cidrs``: ``cidr_allow`` lines (needs ``Net::CIDR``).
    allowed_cidrs: tuple[str, ...] = ()
    #: ``munin_node_denied_cidrs``: ``cidr_deny`` lines, which take precedence
    #: over :attr:`allowed_cidrs`.
    denied_cidrs: tuple[str, ...] = ()
    #: ``munin_plugin_src_path`` (D8): where the packaged plugins live and
    #: where the extra ones are installed. The trailing slash is part of the
    #: value -- the role concatenated, it did not join (D9).
    plugin_src_path: str = "/usr/share/munin/plugins/"
    #: ``munin_plugin_dest_path`` (D8/D9): the directory of enabled plugins.
    plugin_dest_path: str = "/etc/munin/plugins/"
    #: ``munin_node_plugins``: the plugins to enable by symlink.
    plugins: tuple[MuninPlugin, ...] = ()
    #: ``munin_node_install_plugins``: the plugins to install from a
    #: controller-side file or a URL before any of them is linked.
    install_plugins: tuple[MuninInstallPlugin, ...] = ()
    #: ``munin_node_config``: the ``[plugin]`` sections of
    #: ``plugin-conf.d/zzz-ansible.conf``, each a mapping of directive to value.
    #: Insertion order is the file's section order, as ``items() | list`` had it.
    config: dict[str, dict[str, Any]] = {}
    #: ``munin_node_log``: the daemon log file. ``None`` takes the family's
    #: :data:`LOG_BY_FAMILY` entry (D4).
    log: str | None = None
    #: ``munin_node_pid``: the pid file. ``None`` takes the family's
    #: :data:`PID_BY_FAMILY` entry (D4).
    pid: str | None = None

    @field_validator("bind_port", mode="before")
    @classmethod
    def _port_is_text(cls, value: Any) -> Any:
        """``4949`` and ``"4949"`` render the same line; keep one spelling."""
        return str(value) if isinstance(value, int) else value

    @field_validator(
        "bind_host", "bind_port", "plugin_src_path", "plugin_dest_path", "log", "pid"
    )
    @classmethod
    def _non_empty(cls, value: str | None) -> str | None:
        """An empty address/port/path is a typo, not "unset"."""
        if value is not None and not value:
            raise ValueError("must be a non-empty string or null")
        return value


@dataclass(frozen=True)
class _LocalPlugin:
    """One ``copy:`` item, resolved: the installed destination and its bytes."""

    basename: str
    dest: str
    content: str | bytes


@dataclass(frozen=True)
class _RemotePlugin:
    """One ``get_url:`` item, resolved: the installed destination and its URL."""

    basename: str
    dest: str
    url: str


@dataclass(frozen=True)
class _PluginLink:
    """One ``file: state=link`` item, resolved to its two absolute paths."""

    name: str
    path: str
    target: str


@dataclass(frozen=True)
class MuninNodePlan:
    """One host's resolved configure target, built by the body.

    The role's artifacts are the two rendered texts, the plugin files the body
    already read or will download, and the symlinks. It replaces a per-host plan
    dict: under a per-host body the plan is a local, built after ``hv`` resolves
    and before the request wave is built.
    """

    family: str
    conf_content: str
    plugin_conf_content: str
    extra_local: tuple[_LocalPlugin, ...]
    extra_remote: tuple[_RemotePlugin, ...]
    links: tuple[_PluginLink, ...]


# --- pure helpers ------------------------------------------------------------


def render_munin_node_conf(hv: MuninNodeVars, family: str) -> str:
    """``templates/munin-node.conf.j2``, pre-rendered control-side (recipe 4).

    The jinja2 import is inside this function (through
    :func:`reemote.roles._render.jinja2_environment`) so that importing
    ``reemote.roles`` stays clean without the ``reemote[templates]`` extra
    (§17.4). The environment reproduces Ansible's whitespace handling
    byte-for-byte (``trim_blocks=True``, ``lstrip_blocks=False``,
    ``keep_trailing_newline=True``, ``StrictUndefined``); the context uses the
    role's original ``munin_node_*`` names because the bundled template does.
    """
    from ._render import jinja2_environment

    environment = jinja2_environment()
    return environment.from_string(MUNIN_NODE_CONF_TEMPLATE).render(
        munin_node_log=hv.log if hv.log is not None else LOG_BY_FAMILY[family],
        munin_node_pid=hv.pid if hv.pid is not None else PID_BY_FAMILY[family],
        munin_node_host_name=hv.host_name,
        munin_node_allowed_ips=hv.allowed_ips,
        munin_node_allowed_cidrs=hv.allowed_cidrs,
        munin_node_denied_cidrs=hv.denied_cidrs,
        munin_node_bind_host=hv.bind_host,
        munin_node_bind_port=hv.bind_port,
    )


def render_plugin_conf(hv: MuninNodeVars) -> str:
    """``templates/plugin-conf.j2``, pre-rendered control-side.

    An empty :attr:`MuninNodeVars.config` renders the empty string, which is
    what the task wrote: a 0-byte fragment (D11).
    """
    from ._render import jinja2_environment

    environment = jinja2_environment()
    return environment.from_string(PLUGIN_CONF_TEMPLATE).render(
        munin_node_config=hv.config,
    )


def read_plugin_source(src: str) -> str | bytes:
    """The ``copy:`` item's controller-side content (D5).

    Text whenever the bytes decode as UTF-8, raw bytes otherwise -- the same
    rule :func:`~reemote.modules.files.download` applies to a fetched body, so a
    shell-script plugin converges through ``FileContents`` and a compiled one
    through its sha1. Both are hashable, so the request sequence stays
    deterministic.
    """
    data = Path(src).read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data


def munin_node_plan(hv: MuninNodeVars, family: str) -> MuninNodePlan:
    """Freeze the reads the deploy needs: the renders, the plugin paths, the links.

    Control-side work inside the body, before the request wave is built: the two
    Jinja2 templates become plain ``str``s (hashable, identical across waves),
    every ``copy:`` item becomes its content and the ``basename`` destination the
    task computed, and each ``get_url``/link item becomes its two paths.
    """
    extra_local: list[_LocalPlugin] = []
    extra_remote: list[_RemotePlugin] = []
    for item in hv.install_plugins:
        # The two upstream tasks ran as two passes over the one list (D7); the
        # ``src`` pass is built first so the deploy yields it first.
        if item.src is not None:
            basename = PurePosixPath(item.src).name
            extra_local.append(
                _LocalPlugin(
                    basename=basename,
                    dest=f"{hv.plugin_src_path}{basename}",
                    content=read_plugin_source(item.src),
                )
            )
        if item.remote_src is not None:
            basename = PurePosixPath(item.remote_src).name
            extra_remote.append(
                _RemotePlugin(
                    basename=basename,
                    dest=f"{hv.plugin_src_path}{basename}",
                    url=item.remote_src,
                )
            )
    links = tuple(
        # ``item.plugin | default(item.name)``, with D6 already enforced.
        _PluginLink(
            name=item.name,
            path=f"{hv.plugin_dest_path}{item.name}",
            target=f"{hv.plugin_src_path}{item.plugin or item.name}",
        )
        for item in hv.plugins
    )
    return MuninNodePlan(
        family=family,
        conf_content=render_munin_node_conf(hv, family),
        plugin_conf_content=render_plugin_conf(hv),
        extra_local=tuple(extra_local),
        extra_remote=tuple(extra_remote),
        links=links,
    )


def notifying_names(plan: MuninNodePlan) -> tuple[str, ...]:
    """Every request name that queues ``restart munin-node``.

    Enumerated from the same frozen plan the deploy was built from, so the set
    matches the requests exactly -- including the per-item loop names, which
    ``changed_hosts`` can only select by their full spelling. Upstream put
    ``notify`` on the two ``template`` tasks and on all three plugin loops; the
    package task and the final ``service`` task carry none, so their names are
    deliberately absent. Each metadata companion joins because Ansible's
    ``template``/``copy``/``get_url`` report a change on owner/group/mode drift
    as well (D3).
    """
    names = [CONF_INSTALL, CONF_ATTRIBUTES, PLUGIN_CONF_INSTALL, PLUGIN_CONF_ATTRIBUTES]
    names.extend(
        name
        for plugin in plan.extra_local
        for name in local_plugin_names(plugin.basename)
    )
    names.extend(
        name
        for plugin in plan.extra_remote
        for name in remote_plugin_names(plugin.basename)
    )
    names.extend(plugin_link_name(plugin.name) for plugin in plan.links)
    return tuple(names)


# --- the deploy stages --------------------------------------------------------


def install(plan: MuninNodePlan) -> Deploy:
    """``tasks/main.yml``'s two package tasks -- one per family, mutually exclusive.

    The role wrote them as a ``yum`` task gated on ``os_family == 'RedHat'`` and
    an ``apt`` task gated on ``'Debian'``; the body's family guard makes the gate
    structural (D1), so each request keeps its own upstream task name. The
    RedHat one carries the additive ``enablerepo=epel`` scope (D10) and neither
    family refreshes metadata first -- the role never did, and the molecule
    ``pre_tasks`` that did are test scaffolding (D12).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if plan.family == "RedHat":
            yield op(
                dnf.packages,
                name="Ensure munin-node is installed (RedHat)",
                packages=(SERVICE,),
                enable_repos=(EPEL_REPO,),
                sudo=True,
            )
        else:
            yield op(
                apt.packages,
                name="Ensure munin-node is installed (Debian)",
                packages=(SERVICE,),
                sudo=True,
            )

    return deploy


def configure(plan: MuninNodePlan) -> Deploy:
    """The two template tasks, the two plugin loops and the symlink loop.

    The upstream task order is kept: ``munin-node.conf``, the plugin fragment,
    the local plugins, the remote plugins, the enabled links. Every request is
    named from the helpers :func:`notifying_names` reads, and each content write
    is paired with its metadata companion (D3). The two tasks set
    ``owner``/``group`` root explicitly, so the install does too; the plugin
    tasks set only a mode, so theirs inherit the elevated install's root owner.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.install,
            name=CONF_INSTALL,
            content=plan.conf_content,
            dest=CONF_PATH,
            mode=CONF_MODE,
            user=ROOT,
            group=ROOT,
            sudo=True,
        )
        yield op(
            files.file,
            name=CONF_ATTRIBUTES,
            path=CONF_PATH,
            mode=CONF_MODE,
            user=ROOT,
            group=ROOT,
            sudo=True,
        )
        yield op(
            files.install,
            name=PLUGIN_CONF_INSTALL,
            content=plan.plugin_conf_content,
            dest=PLUGIN_CONF_PATH,
            mode=CONF_MODE,
            user=ROOT,
            group=ROOT,
            sudo=True,
        )
        yield op(
            files.file,
            name=PLUGIN_CONF_ATTRIBUTES,
            path=PLUGIN_CONF_PATH,
            mode=CONF_MODE,
            user=ROOT,
            group=ROOT,
            sudo=True,
        )
        for plugin in plan.extra_local:
            install_name, attrs_name = local_plugin_names(plugin.basename)
            yield op(
                files.install,
                name=install_name,
                content=plugin.content,
                dest=plugin.dest,
                mode=PLUGIN_MODE,
                sudo=True,
            )
            yield op(
                files.file,
                name=attrs_name,
                path=plugin.dest,
                mode=PLUGIN_MODE,
                sudo=True,
            )
        for plugin in plan.extra_remote:
            download_name, attrs_name = remote_plugin_names(plugin.basename)
            yield op(
                files.download,
                name=download_name,
                url=plugin.url,
                dest=plugin.dest,
                mode=PLUGIN_MODE,
                sudo=True,
            )
            yield op(
                files.file,
                name=attrs_name,
                path=plugin.dest,
                mode=PLUGIN_MODE,
                sudo=True,
            )
        for plugin in plan.links:
            yield op(
                files.link,
                name=plugin_link_name(plugin.name),
                path=plugin.path,
                target=plugin.target,
                sudo=True,
            )

    return deploy


def start(plan: MuninNodePlan) -> Deploy:
    """The final ``service`` task: ``state=started enabled=yes``.

    Both axes are fact-gated (``SystemdServiceState``/``SystemdServiceEnabled``),
    so a running, enabled unit yields no commands. It carries no ``notify`` in
    the role, so its name is absent from :func:`notifying_names` even though it
    sits in the same wave the checkpoint reports.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            systemd.service,
            name=SERVICE_NAME,
            service=SERVICE,
            running=True,
            enabled=True,
            sudo=True,
        )

    return deploy


def handler(notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart munin-node`` (the role's one handler).

    ``restart_handler`` closes over the notification set the checkpoint read
    produced and branches on ``host.name`` itself, so an unnotified host yields
    nothing and an empty set is the converged no-op. ``restarted=True`` restarts
    a running unit and starts a stopped one -- Ansible's ``state: restarted`` --
    and the request keeps the factory's default name
    ``Restart munin-node (handler)``.
    """
    return restart_handler(notified, SERVICE)


# --- the role ----------------------------------------------------------------


def munin_node(v: VarsSet[MuninNodeVars]) -> Deploy:
    """Install and configure munin-node on Ubuntu and RedHat hosts, run handler.

    Args:
        v: The role's resolved variables, one :class:`MuninNodeVars` per host
            (``resolve_vars(MuninNodeVars, "munin_node", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        ImportError: The ``reemote[templates]`` extra is missing. Both renders
            happen inside the body, while the first request wave is built, so the
            failure arrives at the moment the consumer needs the extra.
        FileNotFoundError: An :attr:`MuninNodeVars.install_plugins` item names a
            ``src`` the controller cannot read. The plan is built before any
            request is yielded, so the host is never contacted (D5).
        ValueError: A role variable is invalid -- an empty plugin name, an
            install item with neither ``src`` nor ``remote_src``, a path that
            would concatenate to nothing. Both pydantic's ``ValidationError``
            and :class:`~reemote.rolevars.RoleVarsError` subclass it, and both
            are raised by :func:`~reemote.rolevars.resolve_vars` before any host
            is contacted; the deploy body itself has no other error path -- no
            barrier to misread, no version to gate on.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # Wave 0: the whole task list -- the family's static plan, no fact
        # barriers -- closed by the role's only barrier. The checkpoint must
        # immediately follow the stage it reports on: a second checkpoint would
        # close the empty handler wave and notify nobody, and nothing here needs
        # one.
        plan = munin_node_plan(hv, host.family)
        yield from install(plan)(host)
        yield from configure(plan)(host)
        yield from start(plan)(host)
        wave_report = yield checkpoint("configure done")

        # Wave 1: the handler, only on the hosts this checkpoint selected.
        notified = changed_hosts(wave_report, notifying_names(plan))
        yield from handler(notified)(host)

    return deploy


__all__ = [
    "MuninInstallPlugin",
    "MuninNodeVars",
    "MuninPlugin",
    "munin_node",
]
