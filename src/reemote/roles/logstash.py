# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Logstash role (migrated from ``geerlingguy.logstash``).
#
# Installs Logstash on Ubuntu and RedHat hosts: on Debian the
# ``apt-transport-https``/``gnupg2`` dependencies, the Elasticsearch signing key
# downloaded into ``/etc/apt/trusted.gpg.d``, the ``artifacts.elastic.co`` apt
# repository (with its change-gated index refresh), the ``logstash`` package and
# the packaged user added to the ``adm`` group (so it can read the syslog); on
# RedHat the ``rpm_key`` import and the ``dnf.repo`` file of ``setup-RedHat.yml``,
# then the package. Family-neutral from there: the rendered ``conf.d`` configs
# (the beats input and the elasticsearch output, plus the five filter files the
# role ships in ``files/filters``), the local-syslog input (created or removed by
# :attr:`LogstashVars.monitor_local_syslog`), the optional SSL key-pair directory
# and its two files, the ``logstash-plugin`` installs of
# :attr:`LogstashVars.install_plugins`, and the started/enabled service; every
# config, filter, syslog and SSL change -- and the group addition and the plugin
# installs -- queues the role's one handler, ``restart logstash``.
# :func:`logstash` is the whole task list and the handler,
# :class:`LogstashVars` is ``defaults/main.yml``, bound from the inventory
# entry's ``logstash`` role mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family -- both
# ``setup-*.yml`` branches of the role are mapped, the ``include_tasks`` OS
# dispatch becoming the family branch inside :func:`install` (the README names
# "RedHat/CentOS Debian/Ubuntu" and CI runs ``rockylinux10``/``ubuntu2404`` even
# though ``meta/main.yml`` lists only Debian/Ubuntu). There is no Alpine branch
# in the role, so an off-target host returns before its first ``yield``, emitting
# no requests, no barriers and no log lines at all.
#
# The stream is two waves and one checkpoint on Ubuntu, plus the role's two
# imperative steps:
#
# 0. :func:`install`, :func:`configure` and :func:`secure` -- the setup pair, the
#    rendered installs with their metadata companions, the shipped filter files,
#    the syslog input, and the SSL directory and copies -- closed by
#    ``checkpoint("configure done")``.
# 1. the ``plugins.yml`` pair of ``act`` barriers -- the ``logstash-plugin list``
#    read and one ``logstash-plugin install`` per missing plugin -- then the
#    ``service`` task and the restart handler, in the role's own
#    flush-at-play-end order.
#
# On RedHat one ``control`` barrier leads, so the stream is three waves: the key
# fetch closes an empty wave 0 (the ``repo_epel`` shape), then the same
# install/configure/secure requests and ``checkpoint("configure done")`` fill
# wave 1, and wave 2 is the same plugin-acts/service/handler tail.
#
# **No fact barriers at all**: the only remote reads are the ``act`` pair the
# ``command`` tasks become (an ``act`` runs every pass, like Ansible's
# ``changed_when: false`` list task), and the RedHat path's control-side key
# fetch. The ``ssl.yml`` copy sources are controller-side files: they are read
# with an ordinary Python read inside the body (the apache ``§3`` recipe -- no
# extra wave), then installed through :func:`reemote.modules.files.install`.
#
# Prerequisites: the config renders use Jinja2 (``{{ }}`` interpolation and two
# Ansible filters), imported only through :mod:`reemote.roles._render` inside the
# render functions, so importing this module never requires it -- rendering needs
# the ``reemote[templates]`` extra. Logstash itself needs a Java runtime: the
# Ansible README's example playbook pulls ``geerlingguy.java`` for it (and
# ``geerlingguy.elasticsearch`` for the output the templates ship points at); the
# migrated answer is to compose the shipped :func:`~reemote.roles.java.java` role
# in the parent deploy (D12) -- the role never installed Java itself, so neither
# does this one.
#
# Deviations from the Ansible role, all deliberate:
#
# * ``apt_key: url=`` becomes a content-idempotent ``files.download`` of the
#   armored key to ``/etc/apt/trusted.gpg.d/logstash.asc`` (D1): Ansible's
#   module re-imports into the legacy global keyring on every run; reemote
#   fetches the URL *control-side*, compares the bytes against the destination
#   and installs only on a real difference. A host that also runs the
#   :func:`~reemote.roles.elasticsearch.elasticsearch` role keeps a second copy
#   of the same keyring file under that role's name -- apt deduplicates by key
#   id, so the trust is identical. The key is deliberately not checksum-pinned:
#   Elastic rotates the artifact.
# * ``apt_repository`` without a ``name``/``filename`` appended its line to
#   ``/etc/apt/sources.list``, and ``apt.repo`` without ``filename`` does
#   exactly the same (D2); ``update_cache: true`` maps to the change-gated
#   ``apt.repo(update_cache=True)`` refresh.
# * the ``template``/``copy`` tasks' ``with_items`` loops become one named
#   request pair per file (D3): the report tree and the notification channel
#   need per-file names the single loop task never had.
# * ``files.file`` metadata companions are added, and their names notify (D4):
#   ``files.install``'s idempotence is content-only, but the role's
#   ``template``/``copy`` tasks enforce ``root:root`` ``0644`` on every run and
#   report a change when it drifts (the elasticsearch/java companion precedent).
# * the ``02-local-syslog-input.conf`` create/remove ``when:`` pair becomes an
#   ``if``/``else`` in the body (D5); both branches notify, exactly as both
#   upstream tasks do.
# * ``command: ./bin/logstash-plugin list`` (``chdir``, ``changed_when: false``,
#   ``register``) becomes an ``act(Shell)`` barrier (D6): the ``chdir`` is
#   inlined into a ``sudo sh -c 'cd … && …'`` chain, the ``Result`` is data so
#   the body checks ``exit_status`` and raises :class:`~reemote.CommandError`,
#   and -- the ``changed_when: false`` counterpart -- the read never feeds the
#   notification set.
# * ``command: ./bin/logstash-plugin install <item>`` (gated on the registered
#   stdout, ``notify``) becomes one ``act(Shell)`` barrier per missing plugin
#   (D7): an ``act`` produces no report entry, so when any install runs the body
#   adds this host to the checkpoint-read notification set itself -- the same
#   ``restart logstash`` the upstream ``notify`` queues, and the plugin action
#   still runs before the restart (handlers flush at play end).
# * ``when: "item not in logstash_plugins_list.stdout"`` is Ansible's
#   *substring* test on the raw stdout, reproduced verbatim (D8): a configured
#   plugin whose name appears inside any reported line -- including another
#   plugin's name -- is not installed, the upstream quirk intact.
# * ``rpm_key: key=<URL>`` becomes a ``control`` fetch of the armored key plus
#   ``dnf.key(src=stream, keyid="d88e42b4")`` (D9): reemote's ``dnf.key`` takes a
#   control-side stream, not a URL the target reads. The pinned short id is the
#   *first* key of the published file (which carries two); it makes the import
#   idempotent through the ``RpmGpgKeys`` fact, and both keys land in the rpm
#   keyring exactly as ``rpm --import`` put them there -- the elasticsearch
#   precedent, same key.
# * ``template logstash.repo.j2`` becomes ``dnf.repo``'s constructed file (D10):
#   ``dnf.repo`` couples the section id and the filename, so the file is
#   ``/etc/yum.repos.d/logstash-<version>.repo`` where upstream wrote
#   ``logstash.repo`` with an ``[logstash-<version>]`` section -- the section id,
#   what ``dnf repolist`` shows, is preserved. ``type=rpm-md`` is dnf's default
#   repo type and ``autorefresh=1`` a yum-era option dnf ignores, so neither
#   line is rendered; no metadata refresh follows the repo because the role's
#   RedHat path ran none.
# * the ``ssl.yml`` copy sources are controller-local paths: the body reads them
#   with a plain ``open()`` (no barrier, no extra wave) and installs the bytes
#   through ``files.install`` (D11) -- transfers never elevate, and the
#   destination directory is root-owned. A model validator requires the key and
#   certificate to be set *together*: upstream would fail its copy loop with an
#   empty ``src`` when only one of the two is set.
# * the Java prerequisite stays with the caller (D12), as in the README's
#   example playbook.
# """

import io
import json
import shlex
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import CommandError, Host
from ..modules import apt, dnf, files, server, systemd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, control

# --- role constants (defaults/main.yml + tasks/setup-Debian.yml / setup-RedHat.yml) --

#: The families with a ``setup-*.yml`` branch in the role: both are migrated,
#: and any other family (there is no Alpine branch) is skipped whole by the
#: body's guard.
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``setup-Debian.yml``'s ``apt: name=[apt-transport-https, gnupg2]``: the
#: https-transport and the ``gpg`` the Elastic key handling needs. One request.
DEPENDENCIES = ("apt-transport-https", "gnupg2")

#: ``setup-Debian.yml``'s ``apt_key: url=`` and ``setup-RedHat.yml``'s
#: ``rpm_key: key=`` -- the armored Elasticsearch signing key, fetched
#: control-side (D1, D9).
KEY_URL = "https://artifacts.elastic.co/GPG-KEY-elasticsearch"

#: The ``apt_key`` mapping's destination (D1): the *armored* key dropped into
#: apt's trusted directory, where a ``.asc`` file is read as armored; the
#: content-only write needs a login-readable mode for its read-back.
KEY_PATH = "/etc/apt/trusted.gpg.d/logstash.asc"
KEY_MODE = "0644"

#: ``apt_repository: repo=`` and ``logstash.repo.j2``'s URL base; the version
#: string selects the repository channel, exactly as the role's
#: ``{{ logstash_version }}`` interpolation, and the apt line lands in
#: ``/etc/apt/sources.list`` (D2).
REPO_URL_BASE = "https://artifacts.elastic.co/packages"
SOURCES_PATH = "/etc/apt/sources.list"

#: The short id of the *first* key in the published armored file (full
#: fingerprint ``46095ACC8548582C1A2699A9D27D666CD88E42B4``; the file carries a
#: second key too and ``rpm --import`` records both). Pinned so the RedHat
#: ``dnf.key`` import is idempotent through the ``RpmGpgKeys`` fact (D9) -- the
#: same key the elasticsearch role imports.
ELASTIC_KEY_ID = "d88e42b4"

#: The service unit every ``service``/``notify`` task acts on -- the role
#: hard-codes the name, so it is a constant.
SERVICE = "logstash"

#: The ``template``/``copy`` tasks' destination directory, and their
#: ``owner: root group: root mode: 0644``.
CONF_DIR = "/etc/logstash/conf.d"
CONF_MODE = "0644"
CONF_USER = "root"
CONF_GROUP = "root"

#: ``setup-Debian.yml``'s ``user:`` task: the packaged ``logstash`` account
#: gains the supplementary ``adm`` group so it can read the local syslog file
#: the ``02-local-syslog-input.conf`` input tails.
USER_NAME = "logstash"
USER_GROUP = "logstash"
USER_GROUPS = ("adm",)

#: The three ``templates/*.j2`` inputs, verbatim. None carries an
#: ``ansible_managed`` header upstream, so none is rendered here either.
#: ``templates/01-beats-input.conf.j2`` -- the ``{% if %}`` guard reads the two
#: raw ``logstash_ssl_*`` strings (empty is falsey, as in Ansible) and the
#: ``basename`` filter the render function registers.
BEATS_INPUT_TEMPLATE = """\
input {
  beats {
    port => {{ logstash_listen_port_beats }}
{% if logstash_ssl_certificate_file and logstash_ssl_key_file %}
    ssl => true
    ssl_certificate => "{{ logstash_ssl_dir }}/{{ logstash_ssl_certificate_file | basename }}"
    ssl_key => "{{ logstash_ssl_dir }}/{{ logstash_ssl_key_file | basename }}"
    ssl_verify_mode => "peer"
    ssl_certificate_authorities => "{{ logstash_ssl_dir }}/{{ logstash_ssl_certificate_file | basename }}"
{% endif %}
  }
}
"""

#: ``templates/02-local-syslog-input.conf.j2`` -- pure substitution.
LOCAL_SYSLOG_TEMPLATE = """\
input {
  file {
    path => "{{ logstash_local_syslog_path }}"
  }
}
"""

#: ``templates/30-elasticsearch-output.conf.j2`` -- the ``to_json`` filter the
#: render function registers turns the hosts tuple into the list literal; the
#: ``%{...}`` free text is not Jinja2 syntax and passes through.
ELASTICSEARCH_OUTPUT_TEMPLATE = """\
output {
  elasticsearch {
    hosts => {{ logstash_elasticsearch_hosts | to_json }}
    index => "%{[@metadata][beat]}-%{+YYYY.MM.dd}"
  }
}
"""

#: ``files/filters/*.conf``, verbatim (D3: the ``copy`` loop's items, but the
#: content is static text, not a template, so it ships as constants and each
#: file becomes an install/companion pair). The backslashes in the grok
#: patterns are raw.
FILTER_FILES: tuple[tuple[str, str], ...] = (
    (
        "10-syslog.conf",
        r"""filter {
  if [type] == "syslog" {
    if [message] =~ /last message repeated [0-9]+ times/ {
      drop { }
    }
    grok {
      match => { "message" => "%{SYSLOGTIMESTAMP:syslog_timestamp} %{SYSLOGHOST:syslog_hostname} %{DATA:syslog_program}(?:\[%{POSINT:syslog_pid}\])?: %{GREEDYDATA:syslog_message}" }
      add_field => [ "received_at", "%{@timestamp}" ]
      add_field => [ "received_from", "%{host}" ]
    }
    syslog_pri { }
    date {
      match => [ "syslog_timestamp", "MMM  d HH:mm:ss", "MMM dd HH:mm:ss" ]
    }
  }
}
""",
    ),
    (
        "11-nginx.conf",
        r"""filter {
  if [type] == "nginx" {
    grok {
      match => { "message" => "%{COMBINEDAPACHELOG}" }
    }
  }
}
""",
    ),
    (
        "12-apache.conf",
        r"""filter {
  if [type] == "apache" {
      grok {
        match => { "message" => "%{COMBINEDAPACHELOG}"}
      }
      date {
        match => [ "timestamp", "dd/MMM/yyyy:HH:mm:ss Z" ]
      }
  }
}
""",
    ),
    (
        "14-solr.conf",
        r"""filter {
  if [type] == "solr" {
    if [message] =~ /org\.apache\.solr\.core\.SolrCore execute/ {
      drop { }
    }
    grok {
      match => { "message" => "<%{POSINT:priority}>%{SYSLOGLINE}"}
    }
    multiline {
      pattern => "(([^\s]+)Exception.+)|(at:.+)"
      stream_identity => "%{logsource}.%{@type}"
      what => "previous"
    }
  }
}
""",
    ),
    (
        "15-drupal.conf",
        r"""filter {
  if [type] == "drupal" {
    grok {
      match => ["message", "%{SYSLOGTIMESTAMP} %{HOSTNAME} %{WORD}: %{URI:drupal_vhost}\|%{NUMBER:drupal_timestamp}\|(?<drupal_action>[^\|]*)\|%{IP:drupal_ip}\|(?<drupal_request_uri>[^\|]*)\|(?<drupal_referer>[^\|]*)\|(?<drupal_uid>[^\|]*)\|(?<drupal_link>[^\|]*)\|%{GREEDYDATA:drupal_message}" ]
    }
  }
}
""",
    ),
)

#: The destinations the two always-rendered templates and the syslog input
#: write to inside ``conf.d`` (the ``.j2`` suffix stripped, as upstream).
BEATS_PATH = f"{CONF_DIR}/01-beats-input.conf"
SYSLOG_PATH = f"{CONF_DIR}/02-local-syslog-input.conf"
OUTPUT_PATH = f"{CONF_DIR}/30-elasticsearch-output.conf"

#: The request names that queue ``restart logstash`` -- the role's one
#: ``notify:`` channel. Upstream it sits on the two ``template`` loop tasks and
#: the ``copy`` filters task (every item), on both sides of the local-syslog
#: pair, on the SSL copy task, on the Debian ``user`` task and on the plugin
#: install command. The metadata companions join because Ansible's
#: ``template``/``copy`` modules report a change on owner/group/mode drift as
#: well (D4). The plugin installs are *not* listed: their ``act`` barriers
#: produce no report entries, and the body adds this host to the set when one
#: runs (D7). The dependency, key, repository, package, SSL-directory and
#: final ``service`` tasks carry no ``notify`` in the role.
NOTIFY_RESTART: frozenset[str] = frozenset(
    {
        "Add Logstash user to adm group",
        "Create beats input configuration",
        "Set beats input configuration attributes",
        "Create elasticsearch output configuration",
        "Set elasticsearch output configuration attributes",
        "Create Logstash configuration file for local syslog",
        "Set local syslog configuration attributes",
        "Ensure configuration for local syslog is absent if disabled",
        "Copy SSL key for logstash-forwarder",
        "Set SSL key attributes",
        "Copy SSL certificate for logstash-forwarder",
        "Set SSL certificate attributes",
        *(
            name
            for filename, _ in FILTER_FILES
            for name in (
                f"Create Logstash filter {filename}",
                f"Set {filename} attributes",
            )
        ),
    }
)


# --- variables ---------------------------------------------------------------


class LogstashVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``logstash`` role mapping, so ``version`` there sets
    :attr:`version`. Every Ansible default is carried over; the only renaming
    is the documented ``logstash_*`` prefix drop.

    The model is frozen and hashable, so a value that reaches
    :func:`~reemote.core.op` hashes (design doc section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``logstash_version``: the Elastic repository channel (``7.x``,
    #: ``8.x``...). It selects the apt line and the ``dnf.repo`` section/baseurl
    #: exactly as the role's ``{{ logstash_version }}`` interpolations did.
    #: Pinning a concrete package version is :attr:`package`'s job.
    version: str = "7.x"
    #: ``logstash_package``: the package name. The README documents pinning a
    #: version *through the name* ("the correct syntax for your platform");
    #: on apt a wildcard name re-installs every pass -- the README's own hint.
    package: str = "logstash"
    #: ``logstash_listen_port_beats``: the ``beats`` input's port.
    listen_port_beats: int = 5044
    #: ``logstash_elasticsearch_hosts``: the output's ``hosts`` list, rendered
    #: through ``to_json`` into the output config.
    elasticsearch_hosts: tuple[str, ...] = ("http://localhost:9200",)
    #: ``logstash_local_syslog_path``: the file the local-syslog input tails.
    local_syslog_path: str = "/var/log/syslog"
    #: ``logstash_monitor_local_syslog``: create the input, or make sure its
    #: config file is absent (both notify, D5).
    monitor_local_syslog: bool = True
    #: ``logstash_dir``: the unpacked installation, the ``chdir`` of both
    #: ``logstash-plugin`` commands.
    logstash_dir: str = "/usr/share/logstash"
    #: ``logstash_ssl_dir``: the destination directory of the SSL pair.
    ssl_dir: str = "/etc/pki/logstash"
    #: ``logstash_ssl_certificate_file``: controller-local path to the
    #: certificate; empty (the default) disables the whole ``ssl.yml`` stage.
    ssl_certificate_file: str = ""
    #: ``logstash_ssl_key_file``: controller-local path to the key. The pair
    #: is both-or-neither (D11).
    ssl_key_file: str = ""
    #: ``logstash_enabled_on_boot``: the final ``service`` task's ``enabled``.
    enabled_on_boot: bool = True
    #: ``logstash_install_plugins``: the plugins the ``plugins.yml`` loop
    #: installs when the list read does not report them.
    install_plugins: tuple[str, ...] = (
        "logstash-input-beats",
        "logstash-filter-multiline",
    )
    #: ``logstash_setup_default_config``: gate for the two template tasks and
    #: the five shipped filter files (the local-syslog input is not gated by
    #: it upstream, and is not gated here either).
    setup_default_config: bool = True

    @field_validator("package", "logstash_dir", "ssl_dir", "local_syslog_path")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        """An empty package/directory/path is a typo, not "unset"."""
        if not value:
            raise ValueError("must be a non-empty string")
        return value

    @model_validator(mode="after")
    def _ssl_pair_together(self) -> "LogstashVars":
        """The SSL key and certificate are set together or not at all (D11).

        Upstream gates ``ssl.yml`` on ``logstash_ssl_key_file`` being non-empty
        and then copies *both* paths -- a certificate left empty fails the
        copy task with an empty ``src``. Rejecting that split at
        ``resolve_vars`` time states the requirement instead of discovering it
        mid-run.
        """
        if bool(self.ssl_key_file) != bool(self.ssl_certificate_file):
            raise ValueError(
                "ssl_key_file and ssl_certificate_file must both be set or "
                "both be empty"
            )
        return self


@dataclass(frozen=True)
class LogstashPlan:
    """One host's resolved deploy target, built by the body.

    The role's resolved artifacts are the rendered config texts, the (already
    read) SSL bytes, both families' repository forms (the apt line, and the
    ``dnf.repo`` section id, baseurl and description from ``logstash.repo.j2``)
    and the flags and names the requests and the plugin acts read. It replaces
    a per-host plan dict: under a per-host body the plan is a local, rendered
    after ``hv`` resolves and before the request wave is built.
    """

    package: str
    enabled_on_boot: bool
    plugins: tuple[str, ...]
    setup_default_config: bool
    monitor_local_syslog: bool
    beats_content: str
    output_content: str
    syslog_content: str
    ssl_dir: str
    ssl_enabled: bool
    ssl_files: tuple[tuple[str, bytes], ...]
    apt_repo_src: str
    dnf_section: str
    dnf_baseurl: str
    dnf_description: str


# --- pure helpers ------------------------------------------------------------


def render_beats_input(hv: LogstashVars) -> str:
    """``templates/01-beats-input.conf.j2``, pre-rendered control-side (recipe 4).

    The jinja2 import is inside this function (through
    :func:`reemote.roles._render.jinja2_environment`) so that importing
    ``reemote.roles`` stays clean without the ``reemote[templates]`` extra
    (§17.4). The environment reproduces Ansible's whitespace handling
    byte-for-byte; ``basename`` stands in for the filter of the same name so
    the bundled template renders verbatim. The raw (possibly empty)
    ``logstash_ssl_*`` strings go into the context because the template's
    ``{% if %}`` guards on their truthiness.
    """
    from ._render import jinja2_environment

    environment = jinja2_environment()
    environment.filters["basename"] = lambda value: PurePosixPath(value).name
    return environment.from_string(BEATS_INPUT_TEMPLATE).render(
        logstash_listen_port_beats=hv.listen_port_beats,
        logstash_ssl_dir=hv.ssl_dir,
        logstash_ssl_certificate_file=hv.ssl_certificate_file,
        logstash_ssl_key_file=hv.ssl_key_file,
    )


def render_local_syslog(hv: LogstashVars) -> str:
    """``templates/02-local-syslog-input.conf.j2``, pre-rendered control-side."""
    from ._render import jinja2_environment

    environment = jinja2_environment()
    return environment.from_string(LOCAL_SYSLOG_TEMPLATE).render(
        logstash_local_syslog_path=hv.local_syslog_path,
    )


def render_elasticsearch_output(hv: LogstashVars) -> str:
    """``templates/30-elasticsearch-output.conf.j2``, pre-rendered control-side.

    ``to_json`` is registered as :func:`json.dumps` over the hosts sequence --
    the same list literal Ansible's filter emits; the ``%{...}`` index pattern
    is not Jinja2 syntax and passes through untouched.
    """
    from ._render import jinja2_environment

    environment = jinja2_environment()
    environment.filters["to_json"] = lambda value: json.dumps(list(value))
    return environment.from_string(ELASTICSEARCH_OUTPUT_TEMPLATE).render(
        logstash_elasticsearch_hosts=hv.elasticsearch_hosts,
    )


def read_ssl_files(hv: LogstashVars) -> tuple[tuple[str, bytes], ...]:
    """The ``ssl.yml`` copy loop's items, read controller-side (D11).

    An ordinary Python read inside the body, not a barrier (the apache §3
    recipe: no extra wave). Each file is installed verbatim -- bytes, so a
    binary certificate converges through the sha1 gate too -- at
    ``ssl_dir/<basename>`` with the task's ``mode: 0644``, in the upstream
    item order: key first, certificate second.
    """
    if not hv.ssl_key_file:
        return ()
    pairs: list[tuple[str, bytes]] = []
    for source in (hv.ssl_key_file, hv.ssl_certificate_file):
        content = Path(source).read_bytes()
        pairs.append((f"{hv.ssl_dir}/{PurePosixPath(source).name}", content))
    return tuple(pairs)


def plugin_list_command(hv: LogstashVars) -> str:
    """``command: ./bin/logstash-plugin list`` with its ``chdir`` inlined (D6).

    ``Shell`` with ``sudo=True`` renders ``"sudo " + command`` verbatim, with
    no ``sh -c`` wrapper of its own, so the ``cd && …`` chain is wrapped
    explicitly here (the daemonize precedent) -- the string that reaches the
    host (and the simulation seed) is the whole quoted command.
    """
    inner = f"cd {shlex.quote(hv.logstash_dir)} && ./bin/logstash-plugin list"
    return f"sh -c {shlex.quote(inner)}"


def plugin_install_command(hv: LogstashVars, plugin: str) -> str:
    """``command: ./bin/logstash-plugin install <item>`` with ``chdir`` inlined (D7)."""
    inner = (
        f"cd {shlex.quote(hv.logstash_dir)}"
        f" && ./bin/logstash-plugin install {shlex.quote(plugin)}"
    )
    return f"sh -c {shlex.quote(inner)}"


def missing_plugins(stdout: str, plugins: tuple[str, ...]) -> tuple[str, ...]:
    """``when: "item not in logstash_plugins_list.stdout"``, faithfully (D8).

    Ansible's ``in`` on the registered stdout is a *substring* test, not a
    line match, so a plugin reported inside any line -- even another plugin's
    name -- counts as installed. That quirk is reproduced verbatim; the
    returned order is the configured order, as the ``with_items`` loop had it.
    """
    return tuple(plugin for plugin in plugins if plugin not in stdout)


def logstash_plan(hv: LogstashVars) -> LogstashPlan:
    """Freeze the reads the deploy needs: the renders, the SSL bytes, the repo forms.

    Control-side work inside the body, before the request wave is built: the
    Jinja2 templates become plain ``str``s (hashable, identical across waves),
    the SSL sources become their bytes, and the version string becomes the
    concrete apt line and repo file (the ``{{ logstash_version }}``
    interpolations of ``setup-Debian.yml`` and ``logstash.repo.j2``).
    """
    return LogstashPlan(
        package=hv.package,
        enabled_on_boot=hv.enabled_on_boot,
        plugins=hv.install_plugins,
        setup_default_config=hv.setup_default_config,
        monitor_local_syslog=hv.monitor_local_syslog,
        beats_content=render_beats_input(hv),
        output_content=render_elasticsearch_output(hv),
        syslog_content=render_local_syslog(hv),
        ssl_dir=hv.ssl_dir,
        ssl_enabled=bool(hv.ssl_key_file),
        ssl_files=read_ssl_files(hv),
        apt_repo_src=f"deb {REPO_URL_BASE}/{hv.version}/apt stable main",
        dnf_section=f"logstash-{hv.version}",
        dnf_baseurl=f"{REPO_URL_BASE}/{hv.version}/yum",
        dnf_description=f"Elastic repository for {hv.version} packages",
    )


# --- the deploy stages --------------------------------------------------------


def install(plan: LogstashPlan) -> Deploy:
    """The family's ``setup-*.yml``, in the role's own task order.

    The plan is entirely static, so this stage is one pure request wave on
    Ubuntu: dependencies, key, repository, package -- the three Debian
    ``apt``/``apt_key``/``apt_repository`` tasks and the ``apt`` install that
    follows them -- plus the closing ``user`` task that grants the packaged
    account the ``adm`` group. On RedHat the stage opens with the migration's
    leading ``control`` barrier (D9) -- the key fetch feeding ``dnf.key`` --
    then the repo file (D10) and the package; the barrier closes the empty
    wave 0 and these requests land in wave 1 with the configure stage. Only
    the ``user`` task carries a ``notify`` here, and only on Debian: its name
    is in :data:`NOTIFY_RESTART`; the key, repository and package requests are
    not.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family == "RedHat":
            # setup-RedHat.yml task 1: rpm_key of the armored Elastic key into
            # the rpm keyring (D9: control-side fetch, pinned short id so the
            # import converges through RpmGpgKeys).
            key_text = yield control(files.fetch_url, KEY_URL)
            yield op(
                dnf.key,
                name="Add Elasticsearch GPG key",
                src=io.BytesIO(key_text.encode("utf-8")),
                keyid=ELASTIC_KEY_ID,
                sudo=True,
            )
            # setup-RedHat.yml task 2: logstash.repo.j2 becomes dnf.repo's
            # constructed file (D10): the version-selected section id, baseurl
            # and name, gpgcheck on and the key URL named, exactly the
            # template's lines that dnf still honours.
            yield op(
                dnf.repo,
                name="Add Logstash repository",
                src=plan.dnf_section,
                baseurl=plan.dnf_baseurl,
                description=plan.dnf_description,
                gpgkey=KEY_URL,
                sudo=True,
            )
        else:
            # setup-Debian.yml task 1: apt name=[apt-transport-https, gnupg2].
            yield op(
                apt.packages,
                name="Ensure required dependencies are installed",
                packages=DEPENDENCIES,
                sudo=True,
            )
            # setup-Debian.yml task 2: apt_key url=... becomes the armored
            # key's content-idempotent download into trusted.gpg.d (D1; the
            # key needs a login-readable 0644 so its read-back converges).
            yield op(
                files.download,
                name="Add Elasticsearch apt key",
                url=KEY_URL,
                dest=KEY_PATH,
                mode=KEY_MODE,
                sudo=True,
            )
            # setup-Debian.yml task 3: apt_repository ... update_cache=true,
            # with no name/filename -- faithfully the same file apt.repo
            # manages when filename is None, /etc/apt/sources.list (D2); the
            # refresh is change-gated inside the operation (issue #14).
            yield op(
                apt.repo,
                name="Add Logstash repository",
                src=plan.apt_repo_src,
                update_cache=True,
                sudo=True,
            )
        # main.yml/setup-*.yml: install {{ logstash_package }}. A version pin
        # rides the package string on both families. The RedHat path ran no
        # metadata refresh after the repo (D10) and the Debian one already
        # refreshed through the repository request, so neither flag is set.
        yield op(
            dnf.packages if host.family == "RedHat" else apt.packages,
            name="Install Logstash",
            packages=(plan.package,),
            present=True,
            sudo=True,
        )
        if host.family != "RedHat":
            # setup-Debian.yml task 5: user name=logstash group=logstash
            # groups=adm, notify: restart logstash. The package request above
            # created the account (it is a same-wave, earlier-yield request --
            # wave order is stream order); ``server.user`` reconciles the
            # group membership through the ``Users`` fact, so a converged
            # host records no change and notifies nobody. RedHat has no twin.
            yield op(
                server.user,
                name="Add Logstash user to adm group",
                user=USER_NAME,
                group=USER_GROUP,
                groups=USER_GROUPS,
                sudo=True,
            )

    return deploy


def configure(plan: LogstashPlan) -> Deploy:
    """The ``config.yml`` tasks, in the role's per-file order (D3, D4).

    One install/companion pair per managed file, all ``root:root`` mode
    ``0644`` -- the tasks' own arguments: the two default-config templates
    (beats input, elasticsearch output), the five shipped filter files, and
    the local-syslog input on its own gate (:attr:`LogstashPlan.monitor_local_syslog`,
    D5 -- the create/remove pair runs whether or not the default config does,
    exactly as upstream). The elevated install ``mkdir -p``'s the destination's
    parent, so ``conf.d`` needs no directory task in either role. Every name
    here notifies (D4): the installs because the upstream tasks carry the
    ``notify``, the companions because Ansible's ``template``/``copy`` modules
    report a change on owner/group/mode drift as well.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if plan.setup_default_config:
            # config.yml task 1's two items (with_items order: 01-beats-input,
            # 30-elasticsearch-output), pre-rendered control-side (recipe 4).
            # files.install's idempotence is content-only: a converged file
            # yields no commands even if its metadata drifted -- hence the
            # companions.
            yield op(
                files.install,
                name="Create beats input configuration",
                content=plan.beats_content,
                dest=BEATS_PATH,
                user=CONF_USER,
                group=CONF_GROUP,
                mode=CONF_MODE,
                sudo=True,
            )
            yield op(
                files.file,
                name="Set beats input configuration attributes",
                path=BEATS_PATH,
                user=CONF_USER,
                group=CONF_GROUP,
                mode=CONF_MODE,
                sudo=True,
            )
            yield op(
                files.install,
                name="Create elasticsearch output configuration",
                content=plan.output_content,
                dest=OUTPUT_PATH,
                user=CONF_USER,
                group=CONF_GROUP,
                mode=CONF_MODE,
                sudo=True,
            )
            yield op(
                files.file,
                name="Set elasticsearch output configuration attributes",
                path=OUTPUT_PATH,
                user=CONF_USER,
                group=CONF_GROUP,
                mode=CONF_MODE,
                sudo=True,
            )
            # config.yml task 2: the five files/filters items, static text
            # shipped as constants (D3), one pair each.
            for filename, content in FILTER_FILES:
                yield op(
                    files.install,
                    name=f"Create Logstash filter {filename}",
                    content=content,
                    dest=f"{CONF_DIR}/{filename}",
                    user=CONF_USER,
                    group=CONF_GROUP,
                    mode=CONF_MODE,
                    sudo=True,
                )
                yield op(
                    files.file,
                    name=f"Set {filename} attributes",
                    path=f"{CONF_DIR}/{filename}",
                    user=CONF_USER,
                    group=CONF_GROUP,
                    mode=CONF_MODE,
                    sudo=True,
                )
        # config.yml tasks 3/4: the local-syslog create/remove pair (D5).
        if plan.monitor_local_syslog:
            yield op(
                files.install,
                name="Create Logstash configuration file for local syslog",
                content=plan.syslog_content,
                dest=SYSLOG_PATH,
                user=CONF_USER,
                group=CONF_GROUP,
                mode=CONF_MODE,
                sudo=True,
            )
            yield op(
                files.file,
                name="Set local syslog configuration attributes",
                path=SYSLOG_PATH,
                user=CONF_USER,
                group=CONF_GROUP,
                mode=CONF_MODE,
                sudo=True,
            )
        else:
            # files.file's removal is idempotent on the existence fact, and a
            # real removal changed the pipeline -- the upstream task notifies.
            yield op(
                files.file,
                name="Ensure configuration for local syslog is absent if disabled",
                path=SYSLOG_PATH,
                present=False,
                sudo=True,
            )

    return deploy


def secure(plan: LogstashPlan) -> Deploy:
    """The ``ssl.yml`` tasks -- only when the SSL pair is set (D11).

    The stage is the default-off opt-in of the role: empty
    :attr:`LogstashVars.ssl_key_file` (the default) emits nothing at all. When
    set, the directory request maps ``file: state=directory mode=0755`` (no
    ``notify`` upstream, so its name is not in :data:`NOTIFY_RESTART`), and
    each controller-side file the body already read (see
    :func:`read_ssl_files`) is installed with the copy task's ``mode: 0644``
    plus its metadata companion -- key first, certificate second, the
    upstream item order.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if not plan.ssl_enabled:
            return
        yield op(
            files.directory,
            name="Ensure Logstash SSL key pair directory exists",
            path=plan.ssl_dir,
            mode="0755",
            sudo=True,
        )
        labels = ("key", "certificate")
        for label, (dest, content) in zip(labels, plan.ssl_files, strict=True):
            yield op(
                files.install,
                name=f"Copy SSL {label} for logstash-forwarder",
                content=content,
                dest=dest,
                mode=CONF_MODE,
                sudo=True,
            )
            yield op(
                files.file,
                name=f"Set SSL {label} attributes",
                path=dest,
                mode=CONF_MODE,
                sudo=True,
            )

    return deploy


def start(plan: LogstashPlan) -> Deploy:
    """The final ``service`` task: started, and enabled per ``logstash_enabled_on_boot``.

    ``systemd.service``'s ``running``/``enabled`` axes are fact-gated and
    converge; the request deliberately comes *before* the handler in the tail
    wave -- Ansible flushed ``restart logstash`` at play end, after this task,
    so a fresh host starts and is then restarted once, not twice started.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        # main.yml: service name=logstash state=started
        # enabled={{ logstash_enabled_on_boot }}.
        yield op(
            systemd.service,
            name="Ensure Logstash is started and enabled on boot",
            service=SERVICE,
            running=True,
            enabled=plan.enabled_on_boot,
            sudo=True,
        )

    return deploy


def handler(notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart logstash`` (the role's one handler).

    ``restart_handler`` closes over the notification set the checkpoint read
    (plus the body's synthetic plugin-install additions, D7) produced and
    branches on ``host.name`` itself, so an unnotified host yields nothing and
    an empty set is the converged no-op. ``restarted=True`` restarts a running
    unit and starts a stopped one -- Ansible's ``state: restarted`` -- and the
    request keeps the factory's default label ``Restart logstash (handler)``.
    """
    return restart_handler(notified, SERVICE)


# --- the role ----------------------------------------------------------------


def logstash(v: VarsSet[LogstashVars]) -> Deploy:
    """Install and configure Logstash on Ubuntu and RedHat hosts, and run its handler.

    Args:
        v: The role's resolved variables, one :class:`LogstashVars` per host
            (``resolve_vars(LogstashVars, "logstash", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        ImportError: The ``reemote[templates]`` extra is missing. The renders
            happen inside the body, while the first request wave is built, so
            the failure arrives at the moment the consumer needs the extra.
        CommandError: A ``logstash-plugin`` action exited non-zero. An ``act``
            barrier's ``Result`` is data, so the body checks it itself (D6,
            D7) and a broken list read or install aborts before the restart
            handler is queued.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # The Debian setup (or, on RedHat, the control key fetch that closes
        # an empty wave 0 first), the configs, the filters, the syslog pair
        # and the SSL stage -- static plan, no fact barriers -- closed by the
        # role's only checkpoint. It must immediately follow the notifying
        # stages: the plugin acts below produce no report entries, and the
        # tail wave's entries would be invisible to a second checkpoint.
        plan = logstash_plan(hv)
        yield from install(plan)(host)
        yield from configure(plan)(host)
        yield from secure(plan)(host)
        wave_report = yield checkpoint("configure done")
        notified = changed_hosts(wave_report, NOTIFY_RESTART)

        # plugins.yml, in-stream (D6, D7): the list read is a barrier every
        # pass runs (the unconditional ``changed_when: false`` task), its
        # stdout gates one install barrier per missing plugin (the ``when:``
        # substring test, D8). The acts run after the install wave applied,
        # so the packaged ``bin/logstash-plugin`` exists; a non-zero exit is a
        # real failure.
        command = plugin_list_command(hv)
        result = yield act(
            Shell, command=command, name="Get list of installed plugins", sudo=True
        )
        if result["exit_status"] != 0:
            raise CommandError(
                host.name, command, result["exit_status"], result["stderr"]
            )
        for plugin in missing_plugins(result["stdout"], plan.plugins):
            command = plugin_install_command(hv, plugin)
            install_result = yield act(
                Shell,
                command=command,
                name=f"Install Logstash plugin {plugin}",
                sudo=True,
            )
            if install_result["exit_status"] != 0:
                raise CommandError(
                    host.name,
                    command,
                    install_result["exit_status"],
                    install_result["stderr"],
                )
            # The install carried a ``notify`` and an act records nothing:
            # queue this host for the restart the way the checkpoint's
            # report entries do (D7).
            notified = notified | {host.name}

        # main.yml's tail, after the flush point Ansible reached at play end:
        # the service task first, then the restart -- and the restart only on
        # the hosts this body's notification set kept.
        yield from start(plan)(host)
        yield from handler(notified)(host)

    return deploy


__all__ = [
    "LogstashVars",
    "logstash",
]
