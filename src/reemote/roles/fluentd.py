# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Fluentd role (migrated from ``geerlingguy.fluentd``).
#
# Installs the Treasure Data ``td-agent`` Fluentd package on Ubuntu and RedHat
# hosts and manages its configuration and plugins: on Ubuntu the
# ``apt-transport-https``/``gnupg2`` dependencies and the ``packages.treasuredata.com``
# apt repository (a URL-signed ``.sources`` drop-in whose signing key the
# repository request fetches and installs itself); on RedHat the same key
# imported into the rpm keyring and the ``setup-RedHat.yml`` yum repo file.
# Family-neutral from there: the ``td-agent`` package (apt or dnf), the rendered
# ``/etc/td-agent/td-agent.conf``, one ``gem.packages`` request per plugin in
# ``fluentd_plugins`` installed through td-agent's bundled ``fluent-gem``, and the
# started/enabled service; a config change queues the role's one handler,
# ``restart fluentd``. :func:`fluentd` is the whole task list and the handler,
# :class:`FluentdVars` is ``defaults/main.yml``, bound from the inventory entry's
# ``fluentd`` role mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family -- both
# ``include_tasks`` branches are migrated, the dispatch becoming the family branch
# inside :func:`configure`. There is no Alpine branch in the role, so an
# off-target host returns before its first ``yield``, emitting no requests, no
# barriers and no log lines at all.
#
# The stream is four waves and one checkpoint on either family, three once
# converged (the kibana/elasticsearch shape with two leading barriers):
#
# 0. the family's one read -- on Ubuntu ``fact(LinuxDistribution)`` for the release
#    codename the apt URL needs, on RedHat the ``control(files.fetch_url)`` key
#    fetch that feeds ``dnf.key`` -- closing wave 0.
# 1. :func:`configure`'s setup half -- the dependencies (Ubuntu), the key and
#    repository, and the ``td-agent`` package -- closed by a
#    ``fact(files.FileExists, fluent-gem)`` barrier that gates the plugin loop
#    (D13).
# 2. :func:`configure`'s configure half -- the rendered config plus its metadata
#    companion, the plugin ``gem.packages`` requests, and the started/enabled
#    service -- closed by ``checkpoint("configure done")``.
# 3. :func:`handler` -- ``restart fluentd``, only on the hosts that checkpoint
#    selected. An empty notification set yields no request, so a converged pass
#    (config unchanged) has no fourth wave at all.
#
# **One fact on Ubuntu, one control on RedHat, one binary probe, and no acts**:
# the reads that feed a request are the Ubuntu release codename (the apt
# repository line is ``.../<version>/<distribution>/<release>/ <release> contrib``,
# exactly the ``ansible_distribution``/``ansible_distribution_release``
# interpolation ``setup-Debian.yml`` performs) and the ``fluent-gem`` existence
# probe (D13); RedHat's repo file uses dnf's own ``$releasever``/``$basearch``, so
# it needs no codename fact, only the key *bytes* for ``dnf.key``. The
# ``fluent-gem`` path is a pure function of ``fluentd_version`` (the role's two
# ``set_fact`` branches), never a probe, and the plugin step is the ``gem``
# module's own operation, so it records a real report entry rather than a command
# barrier.
#
# Prerequisites: the config render uses Jinja2 (the three ``{{ }}`` slots of
# ``templates/td-agent.conf.j2``), imported only through
# :mod:`reemote.roles._render` inside :func:`render_td_agent_conf`, so importing
# this module never requires it -- rendering the config needs the
# ``reemote[templates]`` extra.
#
# Deviations from the Ansible role, all deliberate:
#
# * the ``include_tasks: setup-{Debian,RedHat}.yml`` ``ansible_os_family`` dispatch
#   becomes the family branch inside :func:`configure` and the body's opening
#   guard (D1); there is no Alpine file upstream, so no Alpine branch exists here.
# * ``setup-Debian.yml``'s repo line needs the release codename, so this role reads
#   ``fact(LinuxDistribution)`` where kibana/elasticsearch did not (D2): their
#   Elastic repository URL is version-channel-only; Treasure Data's embeds the
#   distribution id and the Ubuntu codename. A host whose facts yield no codename
#   is a hard error before the repository request is built.
# * ``apt_key: url`` + ``apt_repository`` collapse into one
#   ``apt.sources_file(signed_by=<url>)`` (D3): reemote's URL-signed deb822 form
#   fetches the armored key control-side, installs it into
#   ``/etc/apt/keyrings/td-agent.asc`` and writes the repository line into
#   ``/etc/apt/sources.list.d/td-agent.sources`` with ``Signed-By:`` pointing at it
#   -- the modern replacement for a ``trusted.gpg.d`` drop-in plus a ``sources.list``
#   line (the docker precedent). ``update_cache: true`` rides the same request and,
#   like the module, refreshes only when the file actually changes.
# * the RedHat ``rpm_key: url`` becomes a ``control(files.fetch_url)`` fetch plus
#   ``dnf.key(src=stream, keyid="ab97acbe")`` (D4): reemote's ``dnf.key`` takes a
#   control-side stream, not a URL the target reads (the elasticsearch/kibana
#   recipe). The pinned short id (the primary key's ``AB97ACBE``; the published
#   file also carries a subkey) makes the import idempotent through ``RpmGpgKeys``.
# * the RedHat ``template: td.repo.j2`` becomes ``dnf.repo``'s constructed file
#   (D5): ``dnf.repo`` couples the section id and the filename, so the file is
#   ``/etc/yum.repos.d/treasuredata.repo`` where upstream wrote ``td.repo`` with a
#   ``[treasuredata]`` section -- the section id ``dnf repolist`` shows is preserved.
#   The template's ``baseurl`` keeps dnf's ``$releasever``/``$basearch`` verbatim
#   (dnf expands them at transaction time, exactly as it did for the rendered file).
# * ``main.yml``'s generic ``package: td-agent`` runs through ``dnf.packages`` on
#   RedHat and ``apt.packages`` on Ubuntu under the task name (D6); the generic
#   Ansible module's family dispatch is the branch here.
# * ``template: td-agent.conf.j2`` becomes a control-side Jinja2 render installed
#   by ``files.install`` with a paired ``files.file`` metadata companion (D7): the
#   companion converges ``root``/``root``/``0644`` on unchanged content, which
#   ``files.install``'s content-only idempotence would otherwise miss, and notifies
#   like Ansible's template does on an ownership/mode change (the java/redis/kibana
#   companion precedent).
# * the two ``set_fact: fluent_gem_executable`` tasks collapse to one pure branch on
#   ``fluentd_version`` (D8): the version is a resolved variable, never a fact, so
#   no barrier reads it -- ``< 4`` gives ``/opt/td-agent/embedded/bin/fluent-gem``,
#   ``>= 4`` ``/opt/td-agent/bin/fluent-gem``.
# * ``gem: name=... executable=... state=...`` ``with_items`` over
#   ``fluentd_plugins`` maps to one ``gem.packages`` request per item (D9) -- the
#   reemote ``gem`` operation covers the Ansible ``gem`` module's
#   ``executable``/``user_install``/version-pin surface, and (unlike logstash's
#   command-task plugins) records a real changed/unchanged report entry. A bare
#   string item is a present install of that name; a dict carries
#   ``name``/``version``/``state``.
# * ``service: name={{ fluentd_service_name }}`` becomes ``systemd.service`` (D10)
#   with the running/enabled axes fact-gated and the restarted/reloaded verbs
#   stateless, faithful to Ansible's service module; the service name is a variable
#   here, not the hard-coded constant kibana uses.
# * the plugin ``gem.packages`` loop (and the config/service tail riding the same
#   wave) sits behind a ``fact(files.FileExists, fluent-gem)`` barrier the play did
#   not have (D13): Ansible sequenced the tasks and trusted ``fluent-gem`` to exist
#   once the ``td-agent`` package had installed it, but reemote plans a whole wave
#   before applying it, so each ``gem.packages`` request reads the ``GemPackages``
#   fact (``fluent-gem list``) while its wave is being built -- against a host where
#   the binary is not yet installed, which exits 127. The barrier closes the
#   package wave and defers the config/plugin/service tail to a wave planned only
#   once ``fluent-gem`` provably exists; td-agent ships the binary, so a healthy
#   first install reads ``yes`` and the tail runs in that same invocation (the
#   ruby role's ``GEM_BIN`` barrier, the live double-run converges).
# * ``notify: restart fluentd`` becomes an in-stream ``checkpoint`` +
#   ``changed_hosts`` + ``restart_handler`` (D11); the handler restarts the unit
#   named by :attr:`FluentdVars.service_name`.
# * type gates move to :class:`FluentdVars` and the family guard to the body's
#   opening ``if`` (D12): a wrongly typed variable is a pydantic rejection at
#   :func:`~reemote.rolevars.resolve_vars` time, before any host is contacted.
# """

import io
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import Host
from ..modules import apt, dnf, files, gem, systemd
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint, control, fact

# --- role constants (defaults/main.yml + tasks/setup-Debian.yml / setup-RedHat.yml) --

#: The families with a ``setup-*.yml`` branch in the role: both are migrated,
#: and any other family (there is no Alpine branch) is skipped whole by the
#: body's guard.
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``setup-Debian.yml`` task 1: ``apt: name=[apt-transport-https, gnupg2]`` --
#: the https transport and the ``gpg`` the ``apt_key`` handling needs. One
#: request, and only on the Debian family (RedHat has no dependency task).
DEPENDENCIES = ("apt-transport-https", "gnupg2")

#: ``setup-Debian.yml``'s ``apt_key: url`` / ``setup-RedHat.yml``'s
#: ``rpm_key: key`` -- the ASCII-armored td-agent signing key. On Ubuntu it is
#: fetched inside ``apt.sources_file``'s URL ``signed_by`` (D3); on RedHat by the
#: body's one ``control(files.fetch_url)`` for ``dnf.key`` (D4).
KEY_URL = "https://packages.treasuredata.com/GPG-KEY-td-agent"

#: The short id (last 8 hex of the primary ``AB97ACBE``) of the first --
#: signing -- key in the published armored file, pinned so the RedHat ``dnf.key``
#: import is idempotent through the ``RpmGpgKeys`` fact (D4).
TD_KEY_ID = "ab97acbe"

#: ``apt_repository: repo`` / ``td.repo.j2`` ``baseurl`` host -- Treasure Data's
#: package tree, keyed below by ``fluentd_version``, distribution and release.
REPO_URL_BASE = "http://packages.treasuredata.com"

#: The apt ``.sources`` drop-in base name (D3): ``sources_file`` appends
#: ``.sources`` and the ``.asc`` keyring shares the name, so the Ubuntu files are
#: ``td-agent.sources`` / ``td-agent.asc``.
APT_REPO_NAME = "td-agent"

#: ``td.repo.j2``'s section id, which ``dnf.repo`` also uses as the ``.repo``
#: filename base (D5): ``/etc/yum.repos.d/treasuredata.repo`` with a
#: ``[treasuredata]`` section, matching the template.
YUM_SECTION = "treasuredata"
YUM_DESCRIPTION = "TreasureData"

#: ``main.yml``'s ``template: dest`` -- the Fluentd configuration the package
#: ships and the ``restart fluentd`` handler reloads.
CONFIG_PATH = "/etc/td-agent/td-agent.conf"
CONFIG_MODE = "0644"

#: ``setup-Debian.yml``'s two ``set_fact`` targets in :func:`fluent_gem_executable`
#: (D8): the v4 layout dropped the ``embedded`` path segment.
GEM_EXECUTABLE_V3 = "/opt/td-agent/embedded/bin/fluent-gem"
GEM_EXECUTABLE_V4 = "/opt/td-agent/bin/fluent-gem"

#: ``defaults/main.yml``'s ``fluentd_conf_sources`` block scalar, verbatim
#: (clip keeps the single trailing newline), rendered into the config (D7).
DEFAULT_CONF_SOURCES = (
    "## built-in TCP input\n"
    "## @see http://docs.fluentd.org/articles/in_forward\n"
    "<source>\n"
    "  @type forward\n"
    "  @id input_forward\n"
    "</source>\n"
    "\n"
    "## built-in UNIX socket input\n"
    "#<source>\n"
    "#  type unix\n"
    "#</source>\n"
    "\n"
    "# HTTP input\n"
    "# POST http://localhost:8888/<tag>?json=<json>\n"
    '# POST http://localhost:8888/td.myapp.login?json={"user"%3A"me"}\n'
    "# @see http://docs.fluentd.org/articles/in_http\n"
    "<source>\n"
    "  @type http\n"
    "  @id input_http\n"
    "  port 8888\n"
    "</source>\n"
    "\n"
    "## live debugging agent\n"
    "<source>\n"
    "  @type debug_agent\n"
    "  @id input_debug_agent\n"
    "  bind 127.0.0.1\n"
    "  port 24230\n"
    "</source>\n"
)
#: ``defaults/main.yml``'s ``fluentd_conf_filters`` block scalar.
DEFAULT_CONF_FILTERS = "## Filters go here.\n"
#: ``defaults/main.yml``'s ``fluentd_conf_matches`` block scalar.
DEFAULT_CONF_MATCHES = (
    "# This section matches events whose tag is td.DATABASE.TABLE\n"
    "<match td.*.*>\n"
    "  @type tdlog\n"
    "  @id output_td\n"
    "  apikey YOUR_API_KEY\n"
    "\n"
    "  auto_create_table\n"
    "  <buffer>\n"
    "    @type file\n"
    "    path /var/log/td-agent/buffer/td\n"
    "  </buffer>\n"
    "\n"
    "  <secondary>\n"
    "    @type file\n"
    "    path /var/log/td-agent/failed_records\n"
    "  </secondary>\n"
    "</match>\n"
    "\n"
    "## match tag=debug.** and dump to console\n"
    "<match debug.**>\n"
    "  @type stdout\n"
    "  @id output_stdout\n"
    "</match>\n"
)

#: ``templates/td-agent.conf.j2``, verbatim. Rendered control-side by
#: :func:`render_td_agent_conf` through :func:`~reemote.roles._render.jinja2_environment`,
#: which reproduces Ansible's whitespace handling, so the output is byte-identical
#: to the role's. The context keeps the original ``fluentd_conf_*`` names.
TD_AGENT_CONF_TEMPLATE = (
    "####\n"
    "## Source descriptions:\n"
    "##\n"
    "\n"
    "{{ fluentd_conf_sources }}\n"
    "\n"
    "####\n"
    "## Filter descriptions:\n"
    "##\n"
    "\n"
    "{{ fluentd_conf_filters }}\n"
    "\n"
    "####\n"
    "## Match descriptions:\n"
    "##\n"
    "\n"
    "{{ fluentd_conf_matches }}\n"
)

#: The request names that queue ``restart fluentd`` -- the role's one ``notify:``
#: channel, which sits on the template task. The metadata companion joins it
#: because Ansible's template reports a change on owner/group/mode drift too (D7).
#: The dependency, key, repository, package, plugin and service tasks carry no
#: ``notify`` upstream, so their names are deliberately absent.
NOTIFY_RESTART: frozenset[str] = frozenset(
    {"Configure Fluentd", "Set Fluentd configuration attributes"}
)


# --- variables ---------------------------------------------------------------


class Plugin(BaseModel):
    """One ``fluentd_plugins`` entry in the alternative (dict) format.

    A bare string in the list is normalised to ``Plugin(name=...)`` before
    validation (see :meth:`FluentdVars._coerce_plugins`); ``version`` maps the
    Ansible ``gem`` module's ``version`` and ``state`` its ``state``. The model
    is frozen and hashable so it is a legal field of :class:`FluentdVars`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    version: str | None = None
    state: Literal["present", "absent"] = "present"

    @field_validator("name")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        """A plugin with no name is a typo, not "install nothing"."""
        if not value.strip():
            raise ValueError("plugin name must be a non-empty string")
        return value


class FluentdVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``fluentd`` role mapping, so ``fluentd_version`` there sets
    :attr:`version`. Every Ansible default is carried over; the only renaming is
    the documented ``fluentd_*`` prefix drop. Sequences are tuples so the model
    stays hashable and each value can reach :func:`~reemote.core.op`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``fluentd_version``: the td-agent major version. It selects the repository
    #: URL segment on both families *and* (via :func:`fluent_gem_executable`) the
    #: ``fluent-gem`` path, exactly as the role's ``set_fact`` pair did (D8).
    version: int = 3
    #: ``fluentd_package_state``: what to do with the ``td-agent`` package.
    #: ``absent`` maps to ``present=False``; ``latest`` to ``latest=True`` on the
    #: family's packages operation.
    package_state: Literal["present", "latest", "absent"] = "present"
    #: ``fluentd_service_name``: the unit the service task and the handler act on
    #: (a variable here, not a constant -- D10).
    service_name: str = "td-agent"
    #: ``fluentd_service_state``: the service verb. ``started``/``stopped`` are
    #: fact-gated and converge; ``restarted``/``reloaded`` are stateless.
    service_state: Literal["started", "stopped", "restarted", "reloaded"] = "started"
    #: ``fluentd_service_enabled``: whether the unit starts on boot.
    service_enabled: bool = True
    #: ``fluentd_plugins``: the gems to ensure through ``fluent-gem`` (D9). Each
    #: entry is a bare name or a :class:`Plugin`; a default one-item list matches
    #: the role's ``fluent-plugin-elasticsearch``.
    plugins: tuple[Plugin, ...] = (Plugin(name="fluent-plugin-elasticsearch"),)
    #: ``fluentd_conf_sources``: the ``<source>`` block rendered into the config.
    conf_sources: str = DEFAULT_CONF_SOURCES
    #: ``fluentd_conf_filters``: the ``<filter>`` block.
    conf_filters: str = DEFAULT_CONF_FILTERS
    #: ``fluentd_conf_matches``: the ``<match>`` block.
    conf_matches: str = DEFAULT_CONF_MATCHES

    @field_validator("plugins", mode="before")
    @classmethod
    def _coerce_plugins(cls, value: Any) -> Any:
        """Accept Ansible's mixed string/dict plugin list.

        ``fluentd_plugins`` entries may be a bare gem name or the alternative
        ``{name, version, state}`` mapping; a string is folded into the mapping
        form so :class:`Plugin` validates every entry uniformly.
        """
        if value is None:
            return ()
        coerced: list[Any] = []
        for item in value:
            coerced.append({"name": item} if isinstance(item, str) else item)
        return tuple(coerced)

    @field_validator("service_name")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        """An empty service name is a typo, not "manage nothing"."""
        if not value.strip():
            raise ValueError("service_name must be a non-empty string")
        return value


# --- pure helpers ------------------------------------------------------------


def fluent_gem_executable(version: int) -> str:
    """The ``fluent-gem`` path td-agent ships at this major version (D8).

    The role set it with two ``set_fact`` tasks gated on ``fluentd_version``;
    under a resolved variable that is a plain comparison, so v3 keeps the
    ``embedded`` layout and v4+ the flattened one. Pure and testable.
    """
    return GEM_EXECUTABLE_V3 if version < 4 else GEM_EXECUTABLE_V4


def render_td_agent_conf(hv: FluentdVars) -> str:
    """``templates/td-agent.conf.j2``, pre-rendered control-side (recipe 4, D7).

    The environment reproduces Ansible's whitespace handling byte-for-byte, so
    the three ``{{ fluentd_conf_* }}`` slots expand to exactly what the role's
    template wrote -- each block scalar already carries its trailing newline. The
    jinja2 import is inside this function so importing ``reemote.roles`` stays
    clean without the ``reemote[templates]`` extra (§17.4).
    """
    from ._render import jinja2_environment

    environment = jinja2_environment()
    return environment.from_string(TD_AGENT_CONF_TEMPLATE).render(
        fluentd_conf_sources=hv.conf_sources,
        fluentd_conf_filters=hv.conf_filters,
        fluentd_conf_matches=hv.conf_matches,
    )


@dataclass(frozen=True)
class FluentdPlan:
    """One host's resolved deploy target, built by the body from the vars.

    Everything except the two family barrier reads (the Ubuntu codename, the
    RedHat key bytes) is fixed here: the rendered config, the package name/state,
    the service flags, and the plugin list normalised to ``(gem_spec, present,
    name)`` triples against the version-selected ``fluent-gem``. The repository
    URL segments are built in :func:`configure` because they need the fact.
    """

    config_content: str
    package: str
    package_state: str
    service_name: str
    service_state: str
    service_enabled: bool
    gem_bin: str
    plugins: tuple[tuple[str, bool, str], ...]


def plugin_specs(hv: FluentdVars) -> tuple[tuple[str, bool, str], ...]:
    """Map each plugin entry to ``(gem_spec, present, display_name)`` (D9).

    A version becomes reemote's shared ``<pkg>=<version>`` pin (which
    :func:`gem.packages` translates to gem's ``<pkg>:<version>`` token); a bare
    name is installed unpinned. ``state: absent`` becomes ``present=False``. The
    display name drives the stable per-request label. Pure and testable.
    """
    specs: list[tuple[str, bool, str]] = []
    for plugin in hv.plugins:
        spec = f"{plugin.name}={plugin.version}" if plugin.version else plugin.name
        specs.append((spec, plugin.state == "present", plugin.name))
    return tuple(specs)


def fluentd_plan(hv: FluentdVars) -> FluentdPlan:
    """Freeze the reads the deploy needs: the render, the plugin map, the flags."""
    return FluentdPlan(
        config_content=render_td_agent_conf(hv),
        package="td-agent",
        package_state=hv.package_state,
        service_name=hv.service_name,
        service_state=hv.service_state,
        service_enabled=hv.service_enabled,
        gem_bin=fluent_gem_executable(hv.version),
        plugins=plugin_specs(hv),
    )


def apt_repo_url(version: int, distribution: str, codename: str) -> str:
    """``setup-Debian.yml``'s ``apt_repository`` deb URL (D2, D3).

    ``.../<fluentd_version>/<ansible_distribution>/<ansible_distribution_release>/``,
    each lower-cased exactly as the ``| lower`` filters in the role did. Returns
    the URI only; the suite and ``contrib`` component are passed separately to
    :func:`apt.sources_file`.
    """
    return f"{REPO_URL_BASE}/{version}/{distribution}/{codename}/"


def distribution_parts(info: dict[str, Any]) -> tuple[str, str]:
    """The ``(distribution, codename)`` the apt URL needs from a LinuxDistribution
    read (D2).

    ``name`` is the pretty distro id (``"Ubuntu"``) lower-cased to
    ``ansible_distribution | lower``; ``release_meta.VERSION_CODENAME`` is
    ``ansible_distribution_release`` (the docker precedent). A missing either is
    a hard error -- the repository line would render ``//`` and match no release,
    so the role fails before the request is built rather than writing a broken
    drop-in.
    """
    distribution = (info.get("name") or "").lower()
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not distribution or not codename:
        raise ValueError(
            "cannot read the distribution id and release codename from the "
            f"LinuxDistribution facts (name={info.get('name')!r}, "
            f"release_meta={info.get('release_meta')!r}); the td-agent apt "
            "repository URL needs both"
        )
    return distribution, str(codename)


# --- the deploy stages --------------------------------------------------------


def configure(plan: FluentdPlan, version: int) -> Deploy:
    """``tasks/setup-*.yml`` plus ``tasks/main.yml``, in the role's order.

    The stage opens with the family's one barrier -- the Ubuntu
    ``fact(LinuxDistribution)`` read that feeds the codename-keyed apt URL, the
    RedHat ``control(files.fetch_url)`` that feeds ``dnf.key`` -- which closes
    wave 0, then lays down the dependency/key/repository, package, config, plugin
    and service requests. The order is the role's own, and every task lands on a
    shipped operation. The notifying requests carry the stable names
    :data:`NOTIFY_RESTART` enumerates; the other tasks carry no ``notify``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family == "RedHat":
            # setup-RedHat.yml task 1: rpm_key of the armored td-agent key into
            # the rpm keyring (D4: control-side fetch, pinned short id).
            key_text = yield control(files.fetch_url, KEY_URL)
            yield op(
                dnf.key,
                name="Add td-agent GPG key",
                src=io.BytesIO(key_text.encode("utf-8")),
                keyid=TD_KEY_ID,
                sudo=True,
            )
            # setup-RedHat.yml task 2: td.repo.j2 becomes dnf.repo's constructed
            # file (D5): the [treasuredata] section, the version/redhat/
            # $releasever/$basearch baseurl kept verbatim, gpgcheck on and the key
            # URL named -- exactly the template lines dnf still honours.
            yield op(
                dnf.repo,
                name="Add td-agent repository",
                src=YUM_SECTION,
                baseurl=f"{REPO_URL_BASE}/{version}/redhat/$releasever/$basearch",
                description=YUM_DESCRIPTION,
                gpgcheck=True,
                gpgkey=KEY_URL,
                # Treasure Data publishes no tree for every $releasever/
                # $basearch combination (e.g. the EL10 altarch build), and a
                # repo whose metadata cannot download makes dnf fail the whole
                # transaction -- poisoning every later unrelated install on the
                # host. skip_if_unavailable confines the breakage to this repo.
                skip_if_unavailable=True,
                sudo=True,
            )
        else:
            # setup-Debian.yml: ansible_distribution + ansible_distribution_release
            # feed the repository URL (D2) -- the role's one remote read.
            info = yield fact(LinuxDistribution)
            distribution, codename = distribution_parts(info)
            # task 1: apt name=[apt-transport-https, gnupg2].
            yield op(
                apt.packages,
                name="Add required dependencies",
                packages=DEPENDENCIES,
                sudo=True,
            )
            # task 2 + task 3 folded: apt_key(url) + apt_repository(repo,
            # update_cache) become one URL-signed deb822 sources file (D3); the
            # signing key is fetched and installed by the request itself.
            yield op(
                apt.sources_file,
                name="Add td-agent repository",
                filename=APT_REPO_NAME,
                types=("deb",),
                uris=(apt_repo_url(version, distribution, codename),),
                suites=(codename,),
                components=("contrib",),
                signed_by=KEY_URL,
                update_cache=True,
                sudo=True,
            )
        # main.yml: package name=td-agent state={{ fluentd_package_state }} (D6).
        yield op(
            dnf.packages if host.family == "RedHat" else apt.packages,
            name="Install td-agent",
            packages=(plan.package,),
            present=plan.package_state != "absent",
            latest=plan.package_state == "latest",
            sudo=True,
        )
        # The td-agent package ships its own ``fluent-gem`` interpreter, so the
        # plugin loop below (each ``gem.packages`` reads the GemPackages fact by
        # running ``fluent-gem list``) cannot be *planned* until that binary
        # exists. The package request sits in this wave and a dry pass
        # materializes the whole wave's fact reads before applying anything, so
        # the same-wave probe would hit ``fluent-gem: command not found`` (exit
        # 127) on a host that starts without td-agent (D13). The barrier closes
        # this wave and gates the config/plugin/service tail: a ``no`` answer
        # (a package install that has not landed yet) defers the tail to the next
        # invocation, exactly as the ruby role's GEM_BIN barrier does.
        gem_ok = yield fact(files.FileExists, plan.gem_bin)
        if not gem_ok:
            return
        # main.yml: template td-agent.conf.j2 -> td-agent.conf (root:root 0644,
        # notify restart fluentd), pre-rendered control-side (D7). It rides the
        # gated tail so the role's single checkpoint, which closes this wave, can
        # read the config change and queue the restart -- the restart then lands
        # after the plugin loop, matching upstream's end-of-play ordering.
        yield op(
            files.install,
            name="Configure Fluentd",
            content=plan.config_content,
            dest=CONFIG_PATH,
            user="root",
            group="root",
            mode=CONFIG_MODE,
            sudo=True,
        )
        # The paired files.file converges the root:root 0644 metadata the template
        # enforces on every run and notifies on drift (D7).
        yield op(
            files.file,
            name="Set Fluentd configuration attributes",
            path=CONFIG_PATH,
            user="root",
            group="root",
            mode=CONFIG_MODE,
            sudo=True,
        )
        # main.yml: gem with_items fluentd_plugins through td-agent's fluent-gem
        # (D9): one gem.packages request per plugin, system-scope (sudo).
        for spec, present, plugin_name in plan.plugins:
            verb = "installed" if present else "removed"
            yield op(
                gem.packages,
                name=f"Ensure Fluentd plugin {plugin_name} is {verb}",
                packages=(spec,),
                present=present,
                gem_bin=plan.gem_bin,
                user_install=False,
                sudo=True,
            )
        # main.yml: service name={{ fluentd_service_name }} state/enabled (D10).
        state = plan.service_state
        yield op(
            systemd.service,
            name=f"Ensure {plan.service_name} is started and enabled at boot",
            service=plan.service_name,
            running=state != "stopped",
            restarted=state == "restarted",
            reloaded=state == "reloaded",
            enabled=plan.service_enabled,
            sudo=True,
        )

    return deploy


def handler(notified: frozenset[str], service: str) -> Deploy:
    """``handlers/main.yml``: ``restart fluentd`` (the role's one handler, D11).

    ``restart_handler`` closes over the notification set the checkpoint read
    produced and branches on ``host.name`` itself, so an unnotified host yields
    nothing and an empty set is the converged no-op. ``restarted=True`` restarts
    a running unit and starts a stopped one -- Ansible's ``state: restarted`` --
    and the unit is the service-name variable, not a constant.
    """
    return restart_handler(notified, service)


# --- the role ----------------------------------------------------------------


def fluentd(v: VarsSet[FluentdVars]) -> Deploy:
    """Install and configure td-agent Fluentd on Ubuntu and RedHat hosts, and run its handler.

    Args:
        v: The role's resolved variables, one :class:`FluentdVars` per host
            (``resolve_vars(FluentdVars, "fluentd", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        ImportError: The ``reemote[templates]`` extra is missing. The render
            happens inside the body, while the first wave is built, so the
            failure arrives at the moment the consumer needs the extra.
            Otherwise the role has no in-body error path beyond the Ubuntu
            codename gate, and bad *variables* are rejected earlier, by
            :func:`~reemote.rolevars.resolve_vars`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # The family's one barrier read (codename / key) leads, closing wave 0,
        # then the setup+install+configure+plugin+service requests, closed by the
        # role's only checkpoint. The checkpoint must immediately follow the stage
        # it reports on; the handler wave's entries would be invisible to a second
        # checkpoint, and nothing here needs one.
        yield from configure(fluentd_plan(hv), hv.version)(host)
        wave_report = yield checkpoint("configure done")

        # Wave 2: the restart, only on the hosts this checkpoint selected.
        notified = changed_hosts(wave_report, NOTIFY_RESTART)
        yield from handler(notified, hv.service_name)(host)

    return deploy


__all__ = [
    "FluentdVars",
    "fluentd",
]
