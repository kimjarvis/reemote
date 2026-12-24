# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Passenger role (migrated from ``geerlingguy.passenger``).
#
# Installs Phusion Passenger behind nginx from the vendor apt repository and
# writes the two configuration files the role owns: the Passenger signing key and
# the ``oss-binaries.phusionpassenger.com`` sources line, the ``nginx`` and
# ``libnginx-mod-http-passenger`` packages, the symlink that enables the packaged
# module, a rendered ``/etc/nginx/nginx.conf``, a rendered
# ``/etc/nginx/sites-available/passenger`` vhost with its ``sites-enabled``
# symlink, the optional default-vhost removal and the ``restart nginx`` handler.
# :func:`passenger` is the whole task list and :class:`PassengerVars` is
# ``defaults/main.yml``, bound from the inventory entry's ``passenger`` role
# mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` OS family -- the only family the role can
# actually run on. Every task is ``apt``/``apt_key``/``apt_repository``,
# ``meta/main.yml`` declares Debian and Ubuntu and nothing else, the README
# promises RedHat/CentOS "(soon)", ``vars/RedHat.yml`` feeds one variable
# (``__nginx_user``) that no apt-free task ever reads, and the CI matrix is
# ``ubuntu2404`` alone. There is no Alpine support anywhere, so an Alpine host is
# excluded by the guard as parity, not scope (D1).
#
# The stream carries five waves on a fresh host and four once converged -- the
# two reads, the barrier the templates consume, the ``notify`` checkpoint and the
# handler wave (design doc section 5):
#
# 0. ``fact(LinuxDistribution)`` -- ``name`` decides which arm of both
#    templates' ``ansible_facts.distribution`` gate renders, and
#    ``release_meta.VERSION_CODENAME`` is the repository line's suite.
# 1. ``control(files.fetch_url)`` -- the keyserver lookup is read on the
#    controller (D2); the barrier returns the armored key's text, never a stream.
# 2. :func:`repository` then :func:`install` -- the keyring, the transport
#    package, the sources file, both packages and the module symlink. No barrier
#    sits between them, so they share the wave the CPU read closes.
# 3. :func:`configure` -- the two rendered files, the vhost symlink and the
#    optional default-vhost removal, closed by ``checkpoint("configure done")``,
#    the ``notify`` read.
# 4. :func:`handler` -- ``restart nginx``, only on the hosts that report
#    selected. Nobody notified on a converged host, so the wave disappears.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the family guard is the body's opening ``if`` and covers exactly the
#   ``"Ubuntu"`` family: a host outside it returns before its first ``yield`` and
#   emits no requests, no barriers and no log lines. Debian hosts are declared
#   ``Ubuntu`` (the inventory ``family`` field has three values) but keep their
#   own ``nginx.conf`` -- the ``{% if ansible_facts.distribution %}`` pair is
#   driven by the *gathered* name, so a Debian machine still gets
#   ``passenger_root``/``passenger_ruby`` inline and no ``modules-enabled``
#   include, exactly as upstream's play rendered it.
# * D2: ``apt_key: keyserver=… id=…`` becomes a controller-side fetch of
#   ``https://keyserver.ubuntu.com/pks/lookup?op=get&search=0xD870AB033FB45BD1``
#   plus one ``apt.key`` -- the operation takes a stream, not a keyserver (the
#   ``dnf.key`` #25 case), and :attr:`APT_KEY_ID` is what makes the import
#   idempotent through the ``AptKeys`` fact (#53). The keyring path is explicit
#   because upstream relied on the deprecated ``apt-key adv`` default, which
#   Ubuntu 24.04 no longer needs: ``/etc/apt/trusted.gpg.d/passenger.gpg`` holds
#   the dearmored key, ``0644``. The **id** is not upstream's -- see D11.
# * D3: ``apt_repository`` names its own file. No ``filename`` is set upstream,
#   so :data:`APT_FILENAME` reproduces ansible-core's ``_suggest_filename``
#   output for that exact repo line --
#   ``/etc/apt/sources.list.d/oss_binaries_phusionpassenger_com_apt_passenger.list``
#   -- and ``update_cache: true`` is the operation's own
#   ``update_cache=True``, yielded only after a real sources change (issue #14).
# * D4: ``include_vars: "{{ ansible_facts.os_family }}.yml"`` collapses to the
#   frozen ``www-data`` default (D1's gathered ``name`` covers the one
#   distribution-dependent thing the task list does), and a host whose release
#   file carries no ``VERSION_CODENAME`` raises before the first request that
#   would embed an empty suite.
# * D5: ``file: state=absent`` maps to ``files.file(present=False, force=True)``.
#   Ubuntu's default vhost is a symlink, and reemote's ``File`` fact reads a
#   symlink as "exists and is not a file", so the default ``force=False`` would
#   raise; ``force=True`` is Ansible's type-agnostic removal and takes only the
#   link.
# * D6: ``files.link`` creates the link's parent directory when it is missing
#   (``create_remote_dir=True``, the operation's default). Upstream's
#   ``file: state=link`` would fail on a host with no
#   ``/etc/nginx/modules-enabled``; neither the nginx package nor the passenger
#   module package leaves that directory absent on Ubuntu, so the difference
#   never shows on a supported host.
# * D7: the ``nginx_worker_processes`` default
#   ``"{{ ansible_processor_vcpus | default(ansible_processor_count) }}"`` reads
#   the online CPU count through a ``fact(hardware.Cpus)`` barrier, and the count
#   renders **unquoted** -- this role's default is a plain ``{{ }}`` expression,
#   not the quoted folded scalar the nginx role carries.
# * D8: the play-level ``become`` the role assumes is spelled per-request as
#   ``sudo=True``: reemote has no play, and the run-as user comes from the
#   inventory ``privilege`` section.
# * D9: ``notify: restart nginx`` + ``handlers/main.yml`` is the in-stream
#   checkpoint: only the two template tasks and the default-vhost removal notify,
#   so :data:`NOTIFYING_ALWAYS` plus the flag-gated third name is the whole
#   notification set. The repository and package tasks -- which can restart
#   nothing upstream -- carry no name in it.
# * D10: the role has no task asserting nginx is running or enabled, and adds
#   none here: the packaged postinst starts it, and the handler is the only
#   service verb the role owns. No ``validate: nginx -t`` is invented either.
# * D11: :data:`APT_KEY_ID` is Phusion's **current** repository signing key,
#   ``D870AB033FB45BD1``, not the ``561F9B9CAC40B2F7`` the role pins. Upstream's
#   id is the 2013 key, which Phusion retired when it rotated the linux-repo
#   signing keys for Passenger 6.1.2; importing it still succeeds -- the key is
#   on the keyserver -- but verifies nothing, so ``apt-get update`` answers
#   ``NO_PUBKEY D870AB033FB45BD1`` and the package install fails. Live-verified
#   on Ubuntu 24.04. The keyserver URL is derived from the id, so one constant
#   carries the whole choice.
# * variable validation becomes pydantic validation: every string the templates
#   interpolate is non-empty, ``user`` is either a name or ``None`` (the role's
#   ``when: nginx_user is not defined`` fallback), and a bad value raises
#   ``ValidationError`` (a ``ValueError``, so the runner maps it) in
#   ``resolve_vars`` before any host is contacted.
#
# The role's two templates are carried verbatim and rendered by
# :func:`~reemote.roles._render.jinja2_environment`, so this role needs
# ``reemote[templates]``.
# """

import io
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import Host
from ..modules import apt, files, hardware
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint, control, fact

# --- role constants (defaults/main.yml + tasks/main.yml, Ubuntu path only) ----

#: The Phusion apt signing key's long id -- the position ``apt_key: id`` occupies,
#: and here also the :func:`~reemote.modules.apt.key` idempotence gate (D2), the
#: ``EPEL_KEY_IDS`` precedent from repo_epel. **Not** upstream's value: the role
#: pins ``561F9B9CAC40B2F7``, the 2013 key Phusion stopped signing the repository
#: with when it rotated its linux-repo keys for Passenger 6.1.2, so a faithful
#: import leaves ``apt-get update`` reporting ``NO_PUBKEY D870AB033FB45BD1`` (D11,
#: live-verified). Full fingerprint: ``C6F448ED4BC80A4E95257250D870AB033FB45BD1``.
APT_KEY_ID = "D870AB033FB45BD1"

#: ``apt_key: keyserver: keyserver.ubuntu.com``. reemote reads keys on the
#: controller (D2), and the keyserver's HTTP lookup endpoint serves the same
#: armored key ``gpg --recv-keys`` would have imported.
KEYSERVER_URL = f"https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x{APT_KEY_ID}"

#: Where the key lands: the legacy world-writable trust store ``apt-key adv``
#: wrote is deprecated, so the key is installed as its own file in the directory
#: apt still reads (D2).
KEYRING_PATH = "/etc/apt/trusted.gpg.d/passenger.gpg"

#: ``apt_repository: repo: 'deb https://…/apt/passenger {{ … }} main'``.
REPO_URL = "https://oss-binaries.phusionpassenger.com/apt/passenger"

#: The file :func:`~reemote.modules.apt.repo` writes, derived from the repo line
#: by ansible-core's ``_suggest_filename`` (D3): the ``deb`` keyword and the
#: protocol are dropped, the URL's non-alphanumeric characters become
#: underscores, and only the first remaining word is kept.
APT_FILENAME = "oss_binaries_phusionpassenger_com_apt_passenger"

#: ``apt: name=apt-transport-https state=present`` -- the transitional package
#: the role installs before the https sources line.
TRANSPORT_PACKAGE = "apt-transport-https"

#: ``apt: name: [nginx, libnginx-mod-http-passenger]``, in the role's order.
PACKAGES = ("nginx", "libnginx-mod-http-passenger")

#: ``file: {src: …, dest: …, state: link}`` -- the packaged module load file and
#: the ``modules-enabled`` name nginx's ``include`` reads.
MODULE_LOAD_SRC = "/usr/share/nginx/modules-available/mod-http-passenger.load"
MODULE_LOAD_DEST = "/etc/nginx/modules-enabled/50-mod-http-passenger.conf"

#: The two ``template: dest`` paths and the vhost symlink's ``dest``.
CONF_PATH = "/etc/nginx/nginx.conf"
VHOST_AVAILABLE = "/etc/nginx/sites-available/passenger"
VHOST_ENABLED = "/etc/nginx/sites-enabled/passenger"

#: ``file: {path: …, state: absent}`` -- Ubuntu's packaged default vhost.
DEFAULT_VHOST = "/etc/nginx/sites-enabled/default"

#: ``vars/Debian.yml``'s ``__nginx_user``, the ``set_fact`` fallback the
#: template renders. ``vars/RedHat.yml``'s ``nginx`` is unreachable here (D1).
DEFAULT_NGINX_USER = "www-data"

#: The handler's service (``service: name=nginx state=restarted``).
SERVICE_NAME = "nginx"

#: The request names that notify ``restart nginx`` (D9). The two template tasks
#: always run; the removal task exists only while ``remove_default_vhost``.
NOTIFY_CONF = "Copy Nginx configuration into place"
NOTIFY_VHOST = "Configure passenger virtual host"
NOTIFY_DEFAULT_REMOVAL = "Ensure default virtual host is removed"
NOTIFYING_ALWAYS = (NOTIFY_CONF, NOTIFY_VHOST)

#: ``templates/nginx.conf.j2``, verbatim. Rendered control-side by
#: :func:`render_nginx_conf`; only built-in Jinja2 constructs are used, so the
#: plain :func:`~reemote.roles._render.jinja2_environment` with Ansible's
#: whitespace defaults reproduces the role's bytes (probed against ansible-core
#: for both ``ansible_facts.distribution`` arms). The two ``{% if %}`` gates are
#: kept as written -- :func:`render_nginx_conf` passes the gathered distribution
#: name in an ``ansible_facts`` mapping rather than pre-resolving the branch.
NGINX_CONF_TEMPLATE = """env PATH;
user {{ nginx_user }};
worker_processes {{ nginx_worker_processes }};
pid /run/nginx.pid;

{% if ansible_facts.distribution == 'Ubuntu' %}
include /etc/nginx/modules-enabled/*.conf;
{% endif %}

events {
  worker_connections {{ nginx_worker_connections }};
  # multi_accept on;
}

http {

  ##
  # Basic Settings
  ##

  sendfile on;
  tcp_nopush on;
  tcp_nodelay on;
  keepalive_timeout {{ nginx_keepalive_timeout }};
  types_hash_max_size 2048;
  # server_tokens off;

  # server_names_hash_bucket_size 64;
  # server_name_in_redirect off;

  include /etc/nginx/mime.types;
  default_type application/octet-stream;

  ##
  # Logging Settings
  ##

  access_log /var/log/nginx/access.log;
  error_log /var/log/nginx/error.log;

  ##
  # Gzip Settings
  ##

  gzip on;
  gzip_disable "msie6";

  # gzip_vary on;
  # gzip_proxied any;
  # gzip_comp_level 6;
  # gzip_buffers 16 8k;
  # gzip_http_version 1.1;
  # gzip_types text/plain text/css application/json application/x-javascript text/xml application/xml application/xml+rss text/javascript;

  ##
  # nginx-naxsi config
  ##
  # Uncomment it if you installed nginx-naxsi
  ##

  # include /etc/nginx/naxsi_core.rules;

  {% if ansible_facts.distribution != 'Ubuntu' %}
  ##
  # Phusion Passenger config
  ##
  # Uncomment it if you installed passenger or passenger-enterprise
  ##

  passenger_root {{ passenger_root }};
  passenger_ruby {{ passenger_ruby }};
  {% endif %}

  ##
  # Virtual Host Configs
  ##

  include /etc/nginx/conf.d/*.conf;
  include /etc/nginx/sites-enabled/*;
}
"""

#: ``templates/passenger.j2``, verbatim; rendered once by
#: :func:`render_passenger_vhost`.
PASSENGER_VHOST_TEMPLATE = """server {
  listen 80 default_server;
  server_name {{ passenger_server_name }};
  passenger_enabled on;
  passenger_app_env {{ passenger_app_env }};
  root {{ passenger_app_root }};
}
"""


# --- variables ---------------------------------------------------------------


class PassengerVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``passenger`` role mapping, so ``server_name`` there sets
    :attr:`server_name` (the Ansible name is ``passenger_server_name``) and
    ``worker_connections`` sets :attr:`worker_connections` (Ansible's
    ``nginx_worker_connections``). Both prefixes belong to this one role, whose
    Galaxy name is ``passenger``.

    Two sentinels: :attr:`user` ``None`` reproduces the
    ``set_fact: nginx_user={{ __nginx_user }}`` fallback, and
    :attr:`worker_processes` ``None`` reproduces the fact-fed default
    ``"{{ ansible_processor_vcpus | default(ansible_processor_count) }}"`` -- the
    ``Cpus`` barrier supplies the count (D7).

    The values that reach a template verbatim are ``str``, with
    ``coerce_numbers_to_str`` so an inventory writing ``worker_connections: 1024``
    renders ``1024`` exactly as Jinja would render the integer.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", coerce_numbers_to_str=True)

    # --- passenger.j2 ------------------------------------------------------
    server_name: str = "www.example.com"
    app_root: str = "/opt/example/public"
    app_env: str = "production"

    # --- nginx.conf's passenger directives (Debian arm only) ---------------
    root: str = "/usr/lib/ruby/vendor_ruby/phusion_passenger/locations.ini"
    ruby: str = "/usr/bin/ruby"

    # --- nginx.conf's other directives ------------------------------------
    #: ``None`` falls back to ``www-data`` (``vars/Debian.yml``'s
    #: ``__nginx_user``), as the role's ``set_fact`` does.
    user: str | None = None
    #: ``None`` falls back to the gathered CPU count, unquoted: ``4``.
    worker_processes: str | None = None
    worker_connections: str = "768"
    keepalive_timeout: str = "65"

    # --- toggles ----------------------------------------------------------
    remove_default_vhost: bool = True

    @field_validator(
        "server_name",
        "app_root",
        "app_env",
        "root",
        "ruby",
        "worker_connections",
        "keepalive_timeout",
    )
    @classmethod
    def _not_blank(cls, value: str) -> str:
        """Reject an empty string: every one lands in a config directive."""
        if not value.strip():
            raise ValueError("a template variable cannot be empty")
        return value

    @field_validator("user", "worker_processes")
    @classmethod
    def _optional_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError(
                "an empty value is not allowed; omit the key to use the role's "
                "default (www-data, or the gathered CPU count)"
            )
        return value


@dataclass(frozen=True)
class PassengerPlan:
    """One host's resolved configure targets, built by :func:`configure_plan`.

    Both templates are rendered *before* the first request of the configure wave
    is built, so :func:`configure` is a pure function of this one frozen object
    (and of the variables the wave's own gate reads). The repository wave needs
    neither of the two contents, so it runs on the variables and the distribution
    read directly.
    """

    conf_content: str
    vhost_content: str
    remove_default_vhost: bool


# --- pure helpers ------------------------------------------------------------


def distribution_codename(info: dict[str, Any], host_name: str) -> str:
    """``ansible_facts.distribution_release`` from a ``LinuxDistribution`` read.

    Ubuntu's (and Debian's) ``/etc/os-release`` carries ``VERSION_CODENAME``;
    without it the repository line would name an empty suite and
    ``apt-get update`` would fail on it, so the miss is a hard error rather than
    a silently broken source (the docker/varnish precedent).
    """
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not codename:
        raise ValueError(
            f"{host_name}: cannot read VERSION_CODENAME from the distribution "
            "facts; the Passenger apt repository needs the release codename for "
            "its suite"
        )
    return str(codename)


def render_nginx_conf(
    v: PassengerVars, distribution: str, worker_processes: str
) -> str:
    """``templates/nginx.conf.j2``, pre-rendered control-side.

    ``distribution`` is the gathered ``ansible_facts.distribution`` the template's
    two gates read -- ``"Ubuntu"`` takes the ``modules-enabled`` include, anything
    else takes the inline ``passenger_root``/``passenger_ruby`` pair.
    ``worker_processes`` is already the final spelling: the fact-fed default
    arrives as the bare count, an explicit :attr:`PassengerVars.worker_processes`
    override arrives verbatim. :attr:`PassengerVars.user` ``None`` resolves to
    ``www-data`` here, reproducing the role's ``set_fact`` fallback. The jinja2
    import is inside this function so that importing ``reemote.roles`` stays
    clean without the ``reemote[templates]`` extra.
    """
    from ._render import jinja2_environment

    return jinja2_environment().from_string(NGINX_CONF_TEMPLATE).render(
        ansible_facts={"distribution": distribution},
        nginx_user=v.user or DEFAULT_NGINX_USER,
        nginx_worker_processes=worker_processes,
        nginx_worker_connections=v.worker_connections,
        nginx_keepalive_timeout=v.keepalive_timeout,
        passenger_root=v.root,
        passenger_ruby=v.ruby,
    )


def render_passenger_vhost(v: PassengerVars) -> str:
    """``templates/passenger.j2``, pre-rendered control-side."""
    from ._render import jinja2_environment

    return jinja2_environment().from_string(PASSENGER_VHOST_TEMPLATE).render(
        passenger_server_name=v.server_name,
        passenger_app_env=v.app_env,
        passenger_app_root=v.app_root,
    )


def configure_plan(
    v: PassengerVars, distribution: str, worker_processes: str
) -> PassengerPlan:
    """Render both files and freeze what the configure wave writes.

    Control-side work performed inside the body, after the ``fact(Cpus)``
    barrier: the gathered count feeds the ``worker_processes`` default (the
    role's ``ansible_processor_vcpus``), and both template results are plain
    ``str`` by the time the first request is built.
    """
    return PassengerPlan(
        conf_content=render_nginx_conf(v, distribution, worker_processes),
        vhost_content=render_passenger_vhost(v),
        remove_default_vhost=v.remove_default_vhost,
    )


def notifying_names(plan: PassengerPlan) -> tuple[str, ...]:
    """Every request name that queues ``restart nginx`` (D9).

    Enumerated from the same frozen plan the deploy was built from, so the
    notification set matches the requests exactly: the default-vhost removal is
    in it precisely when the plan carries that request.
    """
    if plan.remove_default_vhost:
        return (*NOTIFYING_ALWAYS, NOTIFY_DEFAULT_REMOVAL)
    return NOTIFYING_ALWAYS


# --- helper deploys ----------------------------------------------------------


def repository(codename: str, key_stream: io.BytesIO) -> Deploy:
    """``tasks/main.yml``'s repository block: key, transport, sources.

    The three tasks stay in the role's own order. ``apt.key`` is gated on
    :data:`APT_KEY_ID` (D2), so a host that already trusts the key yields no
    command; ``apt.repo`` writes the ``.list`` file under the name
    ansible-core's ``_suggest_filename`` would have derived (D3) and refreshes
    the index only on a real change, which is the role's
    ``update_cache: true`` (issue #14).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            apt.key,
            name="Add Passenger apt key",
            src=key_stream,
            dest=KEYRING_PATH,
            keyid=APT_KEY_ID,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Add apt HTTPS capabilities",
            packages=(TRANSPORT_PACKAGE,),
            sudo=True,
        )
        yield op(
            apt.repo,
            name="Add Phusion apt repo",
            src=f"deb {REPO_URL} {codename} main",
            filename=APT_FILENAME,
            update_cache=True,
            sudo=True,
        )

    return deploy


def install() -> Deploy:
    """The package task and the module symlink.

    Both packages come from the vendor repository the previous requests just
    added, and the driver applies each request before pulling the next, so the
    one wave is ordered exactly as the role's task list is. The symlink is
    fact-gated, so an already-enabled module reports no change.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            apt.packages,
            name="Install Nginx and Passenger",
            packages=PACKAGES,
            sudo=True,
        )
        yield op(
            files.link,
            name="Ensure passenger module is enabled",
            path=MODULE_LOAD_DEST,
            target=MODULE_LOAD_SRC,
            sudo=True,
        )

    return deploy


def configure(plan: PassengerPlan) -> Deploy:
    """The two templates, the vhost symlink and the default-vhost removal.

    Every read the role took mid-play (the fact-fed ``worker_processes``, the
    distribution gate, both rendered files) was frozen into the plan inside the
    body, so this deploy is a pure function of static input. Each notifying
    request carries a stable ``name=`` listed by :func:`notifying_names`; the two
    links and the repository tasks notify nothing upstream and are absent here.

    The writes are spool-and-install (``files.install``): a root-owned
    ``/etc/nginx`` file cannot be written by an unprivileged transfer (D8), and
    the mode is the tasks' own ``0644``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.install,
            name=NOTIFY_CONF,
            content=plan.conf_content,
            dest=CONF_PATH,
            mode="0644",
            user="root",
            group="root",
            sudo=True,
        )
        yield op(
            files.install,
            name=NOTIFY_VHOST,
            content=plan.vhost_content,
            dest=VHOST_AVAILABLE,
            mode="0644",
            user="root",
            group="root",
            sudo=True,
        )
        yield op(
            files.link,
            name="Ensure passenger virtual host is enabled",
            path=VHOST_ENABLED,
            target=VHOST_AVAILABLE,
            sudo=True,
        )
        if plan.remove_default_vhost:
            yield op(
                files.file,
                name=NOTIFY_DEFAULT_REMOVAL,
                path=DEFAULT_VHOST,
                present=False,
                force=True,
                sudo=True,
            )

    return deploy


def handler(notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart nginx``, only on notified hosts.

    ``service_handler`` issues the restart for each host in the checkpoint's set
    and nothing at all for an empty set -- the converged no-op the Ansible
    handler gives for free. The verb is ``restarted`` (the handler's
    ``state=restarted``), which also starts a stopped nginx, faithful to
    Ansible's ``service`` module.
    """
    restart = service_handler(notified, (SERVICE_NAME,), action="restarted")

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield from restart(host)

    return deploy


# --- the role ----------------------------------------------------------------


def passenger(v: VarsSet[PassengerVars]) -> Deploy:
    """Install Passenger with nginx on Ubuntu hosts, and run the role's handler.

    Args:
        v: The role's resolved variables, one :class:`PassengerVars` per host
            (``resolve_vars(PassengerVars, "passenger", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns ``None`` for every
        host it runs -- no composing role in the corpus consumes an output
        (§17.2), including the family guard's early return.

    Raises:
        ValueError: The distribution read carries no ``VERSION_CODENAME`` (the
            repository's suite would come out empty), or the CPU count could not
            be determined for the ``worker_processes`` default. Each is raised
            inside the body, after the barrier it reads and before the requests
            it would feed, so nothing is half-configured. An empty template
            variable raises during variable resolution, before any host is
            contacted.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family != "Ubuntu":
            return None

        # Wave 0: the distribution read both templates' gates and the
        # repository suite depend on. Everything after it is a pure function of
        # what this barrier returns.
        info = yield fact(LinuxDistribution)
        distribution = str(info.get("name") or "")
        codename = distribution_codename(info, host.name)

        # Wave 1: the armored key, read on the controller (D2). The barrier
        # returns text so a journal can serialise it; the stream is built here,
        # once, in this single pass -- a module-level stream would be consumed by
        # the first host.
        key_text = yield control(files.fetch_url, KEYSERVER_URL, preview="")

        # Wave 2: the repository block and the packages, sharing the wave the
        # CPU read below closes.
        yield from repository(codename, io.BytesIO(key_text.encode("utf-8")))(host)
        yield from install()(host)

        # The fact(hardware.Cpus) barrier closes this wave, which is what makes
        # the packages installed before the count is read (D7).
        cpus = yield fact(hardware.Cpus)
        if cpus is None:
            raise ValueError(
                f"{host.name}: cannot determine the CPU count for "
                "nginx_worker_processes"
            )

        # Wave 3: the rendered files, closed by the checkpoint the handler reads.
        plan = configure_plan(hv, distribution, hv.worker_processes or str(cpus))
        yield from configure(plan)(host)
        configure_report = yield checkpoint("configure done")
        notified = changed_hosts(configure_report, notifying_names(plan))

        # Wave 4: restart nginx, only on the hosts the checkpoint selected.
        yield from handler(notified)(host)

        return None

    return deploy


__all__ = ["PassengerVars", "passenger"]
