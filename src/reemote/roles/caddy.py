# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The caddy role (migrated from ``caddy-ansible``).
#
# Installs `Caddy <https://caddyserver.com>`_, a Go-based HTTP/2 web server, on
# Ubuntu and RedHat hosts from the GitHub release archives: the release tarball
# downloaded and unpacked under ``caddy_home``, the ``caddy`` binary copied to
# ``/usr/local/bin``, the service account, the ``/etc/caddy`` configuration and
# its ``Caddyfile``, the rendered ``caddy.service`` systemd unit, the optional
# ``cap_net_bind_service`` file capability and the running/enabled unit.
# :func:`caddy` is the whole task list and :class:`CaddyVars` is
# ``defaults/main.yml``, bound from the inventory's ``caddy`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# **Scope: the GitHub-releases path only.** Upstream forks into "download a
# custom build from ``caddyserver.com/api/download``" the moment
# ``caddy_packages`` is non-empty; that branch is out of scope here (deviation
# D1), which is exactly the role's own default (``caddy_packages == []`` means
# ``caddy_use_github``). The migration therefore implements the GitHub path --
# resolve a version, build the release-tarball URL, fetch and extract it -- and
# rejects a non-empty ``packages`` so a caller is never silently served the
# wrong download.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family (both carry
# systemd). A host outside the target family (Alpine's OpenRC) returns before
# its first ``yield`` and emits no requests, no barriers and no log lines.
#
# The stream is one deploy body carrying every barrier type. Four reads sit
# ahead of the change half, each closing a wave: the ``fact(server.Arch)``
# behind the tarball's ``go_arch`` name, the preflight ``act(Shell,
# "systemctl --version")`` the unit template branches on, a ``control`` fetch
# of the GitHub releases API that resolves an empty ``caddy_version`` to the
# newest tag, and the ``act(Shell, "caddy version")`` update probe that
# decides whether the download half runs at all. A fifth barrier -- a
# ``fact(FileExists)`` of the ``Caddyfile`` -- honours ``caddy_config_update``:
# the config is only (re)written when updating is allowed or the file is
# missing. The change requests then share one wave closed by
# ``checkpoint("configure done")``, which fans out to the role's *two*
# handlers: ``Restart caddy`` (queued by the binary copy and the unit
# template) and ``Reload caddy`` (queued by the config write). The setcap
# probe is the last pair of ``act`` barriers, after the handlers have brought
# the service up. Wave counts are host-dependent: a pinned version, a present
# binary or a ``setcap: false`` each drop requests -- and, for ``setcap``, two
# whole waves.
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the ``caddy_packages``-non-empty branch (a custom build fetched from
#   ``caddyserver.com`` with a per-feature ``p=`` query and a ``caddy`` binary
#   rather than a tarball) is scoped out; a non-empty :attr:`CaddyVars.packages`
#   is rejected at resolve time so the migration never silently downloads the
#   wrong artefact. This is the role's own default path.
# * **D2** the ``releases.txt`` / ``version.txt`` / ``features.txt`` host cache
#   under ``caddy_home`` (the ``get_url``/``copy``/``stat`` pair that drove
#   ``caddy_update`` re-downloads) disappears: the version and checksum are
#   read **control-side** every pass, so no cache file is left on the host and
#   :attr:`CaddyVars.update` becomes an inert knob kept for inventory binding.
# * **D3** the download gate is an ``act(Shell, "caddy version")`` probe (the
#   ``node_exporter`` precedent) rather than the changed-state of those cache
#   files: the wanted version is skipped when the installed binary already
#   reports it. A missing binary is exit 127 with empty stdout -- data, not an
#   error, the role's ``failed_when: false`` reading -- and triggers the download.
# * **D4** the tarball is fetched **control-side** by :func:`~reemote.modules.files.unarchive`
#   (spooled to a URL-derived ``/tmp`` path), not by a target-side ``get_url``
#   into ``caddy_home``: the controller needs egress to ``github.com``; the host
#   downloads nothing. ``checksum=`` carries the ``sha512`` from
#   ``caddy_<version>_checksums.txt`` (fetched control-side and parsed), the
#   spelling of Ansible's ``checksum: sha512:<url>``.
# * **D5** ``unarchive``'s ``mode: 0644 owner: caddy_user`` is **not** carried
#   over (``node_exporter`` D4): reemote's ``mode`` is a recursive ``chmod`` of
#   ``dest``, and the binary's real permission comes from the ``files.copy``
#   that installs it ``0755`` at :attr:`CaddyVars.bin_dir`.
# * **D6** ``community.general.capabilities`` (the one genuine library gap: no
#   file-capability operation ships in reemote) becomes an idempotent ``act``
#   pair -- ``getcap`` first, ``setcap cap_net_bind_service+eip`` only when the
#   capability is absent. It runs after the handlers (the role ran it before
#   ``flush_handlers``); the unit's ``AmbientCapabilities=`` already grants the
#   binding at run time, so the reordering is not a start-up regression.
# * **D7** the per-family libcap prerequisite: Ubuntu runs the role's
#   ``apt`` cache refresh (``cache_valid_time: 43200``) and installs
#   ``libcap2-bin``; RedHat installs ``libcap``. Upstream ``packages-dnf.yml``
#   is empty, so a setcap-enabled RHEL host had no source of ``setcap`` -- this
#   migration adds the package so D6 works on both families (a documented fix).
#   The prerequisite is emitted only when :attr:`CaddyVars.setcap` is true.
# * **D8** the two ``handlers/main.yml`` entries keep their distinct
#   notification sets -- ``Restart caddy`` (binary copy + unit template) and
#   ``Reload caddy`` (config write) -- rather than being merged. A host that
#   changed both is restarted then reloaded, exactly as Ansible flushes both.
#   ``systemd: daemon_reload=true`` rides on the restart handler and the final
#   start request, both state-gated so a converged host issues no reload.
# * **D9** the ``uri`` releases-API lookup and the checksum fetch are per-host
#   ``control`` barriers with no ``retries: 3``: an unreachable endpoint raises
#   ``OSError`` straight out of the deploy rather than retrying.
# * **D10** ``caddy_github_token`` is inert. ``files.fetch_url`` exposes no
#   header channel, so the role's ``Authorization: token`` header cannot be
#   reproduced; the GitHub path is used for public releases and needs none.
#   ``caddy_download_timeout`` and ``caddy_log_file`` are likewise inert: the
#   first names a ``get_url`` timeout the control-side fetch does not take, the
#   second feeds no task on the GitHub path.
# * **D11** the unit is a real Jinja2 template (conditionals on the systemd
#   version, the network dependency, the nproc limit and the environment maps),
#   so it renders through :func:`reemote.roles._render.jinja2_environment` and
#   needs ``reemote[templates]``. Two ports of the bundled template: the
#   Ansible-only ``| int`` filter on ``caddy_systemd_version`` is dropped (the
#   version is parsed to an ``int`` in the body), and ``ansible_managed`` is
#   frozen to a static ``;``-decorated banner instead of a timestamped string,
#   so a re-render of unchanged inputs is byte-identical and reports no change.
# """

import json
import re
from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import Host
from ..modules import apt, dnf, files, server, systemd
from ..modules.files import FileExists
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, control, fact

# --- role constants (defaults/main.yml + vars/main.yml, Ubuntu + RedHat) -------

#: OS families this role targets. Alpine is excluded: it uses OpenRC, and the
#: preflight asserts ``service_mgr == systemd``.
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")

#: The GitHub releases API that resolves an empty ``caddy_version`` (D3).
LATEST_RELEASE_API_URL = (
    "https://api.github.com/repos/caddyserver/caddy/releases/latest"
)

#: The GitHub release download base of the ``caddy_url`` formula (github-url.yml).
RELEASE_DOWNLOAD_BASE = "https://github.com/caddyserver/caddy/releases/download"

#: ``go_arch_map`` from ``vars/main.yml``: ``uname -m`` -> GitHub's spelling.
GO_ARCH_MAP: dict[str, str] = {
    "i386": "386",
    "x86_64": "amd64",
    "aarch64": "arm64",
    "armv7l": "armv7",
    "armv6l": "armv6",
}

#: ``caddy_os`` -- the platform token in the archive name.
DEFAULT_OS = "linux"

#: The libcap packages that supply ``getcap``/``setcap`` per family (D7).
APT_LIBCAP_PACKAGE = "libcap2-bin"
DNF_LIBCAP_PACKAGE = "libcap"

#: The ``apt`` cache validity window ``packages-apt.yml`` asks for.
CACHE_VALID_TIME = 43200

#: The capability ``community.general.capabilities`` managed (D6).
CAPABILITY = "cap_net_bind_service"
CAPABILITY_SPEC = "cap_net_bind_service+eip"

#: The frozen ``ansible_managed`` banner, ``;``-decorated (D11).
ANSIBLE_MANAGED = (
    "; Ansible managed\n;\n; Do not edit this file manually it will be overwritten."
)

#: The systemd ``Restart=`` policies ``caddy_systemd_restart`` accepts.
RESTART_POLICIES: tuple[str, ...] = (
    "no",
    "on-success",
    "on-failure",
    "on-abnormal",
    "on-abort",
    "on-watchdog",
    "always",
)

#: The three tasks that notify a handler, by request name (the channel, D8).
COPY_NAME = "Copy Caddy binary into place."
CONFIG_NAME = "Create Caddy configuration."
UNIT_NAME = "Template Caddy systemd unit."
RESTART_NOTIFYING = (COPY_NAME, UNIT_NAME)
RELOAD_NOTIFYING = (CONFIG_NAME,)

#: The two handlers (``handlers/main.yml``), by request name.
RESTART_HANDLER = "Restart Caddy (handler)"
RELOAD_HANDLER = "Reload Caddy (handler)"

#: The bundled ``templates/caddy.service``, ported to plain Jinja2 (D11): the
#: ``| int`` filter is dropped (the version arrives as an ``int``) and line 1
#: interpolates the frozen ``ANSIBLE_MANAGED`` banner.
UNIT_TEMPLATE = """{{ header }}
; source: https://github.com/mholt/caddy/blob/master/dist/init/linux-systemd/caddy.service
; version: 6be0386
; changes: Set variables via Ansible

[Unit]
Description=Caddy HTTP/2 web server
Documentation=https://caddyserver.com/docs
After=network-online.target
{% if caddy_systemd_network_dependency %}
Wants=network-online.target systemd-networkd-wait-online.service
{% endif %}
{% if caddy_systemd_version >= 230 %}
StartLimitIntervalSec={{ caddy_systemd_restart_startlimitinterval }}
StartLimitBurst={{ caddy_systemd_restart_startlimitburst }}
{% endif %}

[Service]
Restart={{ caddy_systemd_restart }}
{% if caddy_systemd_version < 230 %}
StartLimitInterval={{ caddy_systemd_restart_startlimitinterval }}
StartLimitBurst={{ caddy_systemd_restart_startlimitburst }}
{% endif %}

; User and group the process will run as.
User={{ caddy_user }}
Group={{ caddy_user }}

; Letsencrypt-issued certificates will be written to this directory.
Environment=CADDYPATH={{ caddy_certs_dir }}

ExecStart="{{ caddy_bin_dir }}/caddy" run --environ --config "{{ caddy_conf_dir }}/{{ caddy_conf_filename }}" {{ caddy_additional_args }}
ExecReload="{{ caddy_bin_dir }}/caddy" reload --config "{{ caddy_conf_dir }}/{{ caddy_conf_filename }}"

; Limit the number of file descriptors; see `man systemd.exec` for more limit settings.
LimitNOFILE=1048576
{% if caddy_systemd_nproc_limit > 0 %}
; Limit the number of caddy threads.
LimitNPROC={{ caddy_systemd_nproc_limit }}
{% endif %}

; Use private /tmp and /var/tmp, which are discarded after caddy stops.
PrivateTmp={{ caddy_systemd_private_tmp }}
; Use a minimal /dev
PrivateDevices={{ caddy_systemd_private_devices }}
; Hide /home, /root, and /run/user. Nobody will steal your SSH-keys.
ProtectHome={{ caddy_systemd_protect_home }}
; Make /usr, /boot, /etc and possibly some more folders read-only.
ProtectSystem={{ caddy_systemd_protect_system }}
; ... except {{ caddy_certs_dir }}, because we want Letsencrypt-certificates there.
;   This merely retains r/w access rights, it does not add any new. Must still be writable on the host!
ReadWriteDirectories={{ caddy_certs_dir }} {{ caddy_log_dir }}

{% if caddy_systemd_capabilities_enabled %}
; The following additional security directives only work with systemd v229 or later.
; They further retrict privileges that can be gained by caddy.
; Note that you may have to add capabilities required by any plugins in use.
CapabilityBoundingSet={{ caddy_systemd_capabilities }}
AmbientCapabilities={{ caddy_systemd_capabilities }}
NoNewPrivileges=true

{% endif %}
{% if caddy_environment_variables | length %}

; Additional environment variables:

{% for key, value in caddy_environment_variables.items() %}
Environment={{ key }}={{ value }}
{% endfor %}

{% endif %}
{% if caddy_environment_files | length %}

; Additional environment files:

{% for path in caddy_environment_files %}
EnvironmentFile={{ path }}
{% endfor %}

{% endif %}
[Install]
WantedBy=multi-user.target
"""

#: The default ``caddy_config`` (the YAML block scalar of ``defaults/main.yml``).
DEFAULT_CONFIG = 'http://localhost:2020\nrespond "Hello, world!"\n'


# --- variables ---------------------------------------------------------------


class EnvironmentVariable(BaseModel):
    """One ``caddy_environment_variables`` entry, modelled (D11).

    The upstream value is a mapping; a frozen model keeps :class:`CaddyVars`
    hashable (a ``dict`` field would not be) while reproducing the template's
    ``{% for key, value in ...items() %}``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    value: str


class CaddyVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``caddy`` role mapping, so ``conf_dir`` there sets
    :attr:`conf_dir`. The model is frozen, so it stays hashable through the
    deploy body, and ``extra="forbid"`` turns a typo in that mapping into a
    ``ValidationError`` raised before any host is contacted.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``caddy_version`` -- the release to install. ``""`` (the default) means
    #: "latest", resolved through the GitHub releases API (deviation D3).
    version: str = ""
    #: ``caddy_user`` -- the service account name and primary group.
    user: str = "www-data"
    #: ``caddy_home`` -- the account home and the tarball's extract directory.
    home: str = "/home/caddy"
    #: ``caddy_bin_dir`` -- where the binary is installed (``caddy`` is appended).
    bin_dir: str = "/usr/local/bin"
    #: ``caddy_conf_dir`` -- the directory holding the ``Caddyfile``.
    conf_dir: str = "/etc/caddy"
    #: ``caddy_conf_filename`` -- the configuration file name inside ``conf_dir``.
    conf_filename: str = "Caddyfile"
    #: ``caddy_certs_dir`` -- the read-write certificate directory in the unit.
    certs_dir: str = "/etc/ssl/caddy"
    #: ``caddy_log_dir`` -- the read-write log directory in the unit.
    log_dir: str = "/var/log/caddy"
    #: ``caddy_config`` -- the ``Caddyfile`` content written when permitted.
    config: str = DEFAULT_CONFIG
    #: ``caddy_config_update`` -- overwrite an existing ``Caddyfile`` when true;
    #: when false the file is written only if missing (honoured via a
    #: ``fact(FileExists)`` barrier).
    config_update: bool = True
    #: ``caddy_service_name`` -- the unit file name under ``/etc/systemd/system``.
    service_name: str = "caddy.service"
    #: ``caddy_os`` -- the platform token in the release archive name.
    os: str = DEFAULT_OS
    #: ``caddy_setcap`` -- manage ``cap_net_bind_service`` on the binary (D6/D7).
    setcap: bool = True
    #: ``caddy_additional_args`` -- extra flags appended to ``ExecStart``.
    additional_args: str = ""
    #: ``caddy_systemd_network_dependency`` -- emit the ``network-online`` block.
    systemd_network_dependency: bool = True
    #: ``caddy_systemd_capabilities`` -- the ``CapabilityBoundingSet``/
    #: ``AmbientCapabilities`` value in the unit.
    systemd_capabilities: str = "CAP_NET_BIND_SERVICE"
    #: ``caddy_systemd_capabilities_enabled`` -- emit the capabilities block.
    systemd_capabilities_enabled: bool = True
    #: ``caddy_systemd_nproc_limit`` -- emit ``LimitNPROC`` when greater than 0.
    systemd_nproc_limit: int = 0
    #: ``caddy_systemd_private_devices`` -- the ``PrivateDevices=`` value.
    systemd_private_devices: str = "true"
    #: ``caddy_systemd_private_tmp`` -- the ``PrivateTmp=`` value.
    systemd_private_tmp: str = "true"
    #: ``caddy_systemd_protect_home`` -- the ``ProtectHome=`` value.
    systemd_protect_home: str = "false"
    #: ``caddy_systemd_protect_system`` -- the ``ProtectSystem=`` value.
    systemd_protect_system: str = "full"
    #: ``caddy_systemd_restart`` -- the unit's ``Restart=`` policy.
    systemd_restart: str = "on-failure"
    #: ``caddy_systemd_restart_startlimitburst`` -- ``StartLimitBurst=`` value.
    systemd_restart_startlimitburst: str = "5"
    #: ``caddy_systemd_restart_startlimitinterval`` -- ``StartLimitInterval(=Sec)``.
    systemd_restart_startlimitinterval: str = "86400"
    #: ``caddy_environment_files`` -- extra ``EnvironmentFile=`` lines.
    environment_files: tuple[str, ...] = ()
    #: ``caddy_environment_variables`` -- extra ``Environment=`` lines (D11).
    environment_variables: tuple[EnvironmentVariable, ...] = ()

    # Kept so an existing inventory still binds; each is inert on the GitHub
    # path -- see deviations D1, D2 and D10.
    #: ``caddy_packages`` -- the custom-build feature list. Must stay empty (D1).
    packages: tuple[str, ...] = ()
    #: ``caddy_url_base`` -- the custom-build download base (inert, D1).
    url_base: str = "https://caddyserver.com/api/download"
    #: ``caddy_update`` -- the host-cache refresh flag (inert, D2).
    update: bool = True
    #: ``caddy_github_token`` -- the releases API token (inert, D10).
    github_token: str = ""
    #: ``caddy_download_timeout`` -- the ``get_url`` timeout (inert, D10).
    download_timeout: int = 300
    #: ``caddy_log_file`` -- unused on the GitHub path (inert, D10).
    log_file: str = "stdout"

    @model_validator(mode="after")
    def _github_only(self) -> "CaddyVars":
        """Reject the custom-build path, which is out of scope (deviation D1)."""
        if self.packages:
            raise ValueError(
                "caddy packages (a custom build from caddyserver.com) is out of "
                "scope for this role; leave caddy_packages empty to install from "
                "the GitHub releases (deviation D1)"
            )
        return self

    @field_validator("version")
    @classmethod
    def _version_form(cls, value: str) -> str:
        """``""`` means latest; otherwise a plain, path-safe release name."""
        value = value.strip()
        if value and ("/" in value or " " in value or value.startswith(".")):
            raise ValueError(
                f"caddy_version must be a plain release name or empty, got {value!r}"
            )
        return value

    @field_validator("bin_dir", "conf_dir", "certs_dir", "log_dir", "home")
    @classmethod
    def _paths_absolute(cls, value: str) -> str:
        """Every path reaches a file or a unit directive; keep them absolute."""
        if not isinstance(value, str) or not value.startswith("/"):
            raise ValueError(f"caddy paths must be absolute, got {value!r}")
        return value.rstrip("/") if value != "/" else value

    @field_validator("conf_filename", "service_name")
    @classmethod
    def _basename_plain(cls, value: str) -> str:
        """A file name, not a path: it is joined onto a directory."""
        if not value or "/" in value:
            raise ValueError(f"caddy file/service name must be a plain basename, got {value!r}")
        return value

    @field_validator("os")
    @classmethod
    def _os_nonempty(cls, value: str) -> str:
        """The platform token in the archive name."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"caddy_os must be non-empty, got {value!r}")
        return value.strip()

    @field_validator("systemd_restart")
    @classmethod
    def _restart_known(cls, value: str) -> str:
        """Only systemd's own ``Restart=`` vocabulary."""
        if value not in RESTART_POLICIES:
            raise ValueError(
                f"caddy_systemd_restart must be one of "
                f"{', '.join(RESTART_POLICIES)}, got {value!r}"
            )
        return value

    @field_validator("systemd_nproc_limit")
    @classmethod
    def _nproc_nonnegative(cls, value: int) -> int:
        """``0`` omits ``LimitNPROC``; a negative limit is meaningless."""
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(
                f"caddy_systemd_nproc_limit must be a non-negative int, got {value!r}"
            )
        return value


# --- pure helpers ------------------------------------------------------------


def bin_path(hv: CaddyVars) -> str:
    """``caddy_bin`` from ``vars/main.yml``: ``<bin_dir>/caddy``."""
    return f"{hv.bin_dir}/caddy"


def go_arch_for(machine: str) -> str:
    """``go_arch`` from ``vars/main.yml``: the map, else the machine verbatim."""
    return GO_ARCH_MAP.get(machine, machine)


def version_command(hv: CaddyVars) -> str:
    """The update probe's command (D3): ``<bin> version``, unescalated."""
    return f"{bin_path(hv)} version"


def download_url(version: str, os_name: str, arch: str) -> str:
    """``caddy_url`` from ``github-url.yml`` for a GitHub release."""
    return (
        f"{RELEASE_DOWNLOAD_BASE}/v{version}/"
        f"caddy_{version}_{os_name}_{arch}.tar.gz"
    )


def checksum_url(version: str, os_name: str) -> str:
    """The ``caddy_checksum_url`` target: ``caddy_<version>_checksums.txt``."""
    return (
        f"{RELEASE_DOWNLOAD_BASE}/v{version}/caddy_{version}_checksums.txt"
    )


def parse_release_tag(text: str) -> str:
    """``github-url.yml``'s ``regex_replace('^v', '')`` on the API ``tag_name``.

    Raises:
        ValueError: The response is not a JSON object with a non-empty
            ``tag_name`` -- no version can be derived.
    """
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(
            f"{LATEST_RELEASE_API_URL} did not return a JSON object: {text[:80]!r}"
        ) from exc
    tag = payload.get("tag_name") if isinstance(payload, dict) else None
    if not isinstance(tag, str) or not tag:
        raise ValueError(f"{LATEST_RELEASE_API_URL} returned no 'tag_name': {text[:80]!r}")
    return re.sub(r"^v", "", tag)


def parse_systemd_version(stdout: str) -> int:
    """``preflight.yml``'s ``stdout_lines[0].split(' ')[1]``, as an ``int``.

    ``systemctl --version`` opens with ``systemd <N> (...)``; ``<N>`` selects the
    ``StartLimitIntervalSec``/``StartLimitInterval`` branch of the unit template
    (``>= 230`` vs ``< 230``).

    Raises:
        ValueError: The banner has no parseable version token.
    """
    first = stdout.splitlines()[0] if stdout else ""
    parts = first.split()
    if len(parts) < 2 or not parts[1].isdigit():
        raise ValueError(f"could not parse a systemd version from {first!r}")
    return int(parts[1])


def parse_checksum(text: str, archive: str) -> str:
    """The ``sha512:`` value for ``archive`` inside a Caddy checksums file.

    Each line is ``<hexdigest>  <filename>``. The digest is returned with the
    ``sha512:`` prefix :func:`~reemote.modules.files.unarchive` expects.

    Raises:
        ValueError: No line names the archive, so the download is unverified.
    """
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].lstrip("*") == archive:
            return f"sha512:{parts[0]}"
    raise ValueError(f"no sha512 line for {archive!r} in the checksums file")


def render_unit(hv: CaddyVars, systemd_version: int) -> str:
    """``templates/caddy.service`` rendered control-side (deviation D11).

    The jinja2 import is inside this function so importing ``reemote.roles``
    stays clean without the ``reemote[templates]`` extra (§17.4).
    """
    from ._render import jinja2_environment

    return jinja2_environment().from_string(UNIT_TEMPLATE).render(
        header=ANSIBLE_MANAGED,
        caddy_systemd_network_dependency=hv.systemd_network_dependency,
        caddy_systemd_version=systemd_version,
        caddy_systemd_restart_startlimitinterval=hv.systemd_restart_startlimitinterval,
        caddy_systemd_restart_startlimitburst=hv.systemd_restart_startlimitburst,
        caddy_systemd_restart=hv.systemd_restart,
        caddy_user=hv.user,
        caddy_certs_dir=hv.certs_dir,
        caddy_bin_dir=hv.bin_dir,
        caddy_conf_dir=hv.conf_dir,
        caddy_conf_filename=hv.conf_filename,
        caddy_additional_args=hv.additional_args,
        caddy_systemd_nproc_limit=hv.systemd_nproc_limit,
        caddy_systemd_private_tmp=hv.systemd_private_tmp,
        caddy_systemd_private_devices=hv.systemd_private_devices,
        caddy_systemd_protect_home=hv.systemd_protect_home,
        caddy_systemd_protect_system=hv.systemd_protect_system,
        caddy_log_dir=hv.log_dir,
        caddy_systemd_capabilities_enabled=hv.systemd_capabilities_enabled,
        caddy_systemd_capabilities=hv.systemd_capabilities,
        caddy_environment_variables={
            env.name: env.value for env in hv.environment_variables
        },
        caddy_environment_files=list(hv.environment_files),
    )


# --- the deploy stages (each returns a per-host generator) --------------------


def prerequisites(hv: CaddyVars, family: str) -> Deploy:
    """``packages-<pkgmgr>.yml`` -- the libcap prerequisite for setcap (D7).

    Emitted only when :attr:`CaddyVars.setcap` is true: Ubuntu refreshes the
    apt cache (``cache_valid_time``) and installs ``libcap2-bin``; RedHat
    installs ``libcap`` (upstream's ``packages-dnf.yml`` is empty, which left a
    RHEL host with no ``setcap`` at all). Nothing here notifies a handler.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if family == "RedHat":
            yield op(
                dnf.packages,
                name="Install libcap (setcap prerequisite).",
                packages=(DNF_LIBCAP_PACKAGE,),
                present=True,
                sudo=True,
            )
            return
        yield op(
            apt.update,
            name="Update the apt cache.",
            cache_valid_time=CACHE_VALID_TIME,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Install libcap2-bin (setcap prerequisite).",
            packages=(APT_LIBCAP_PACKAGE,),
            present=True,
            sudo=True,
        )

    return deploy


def download(hv: CaddyVars, version: str, arch: str, checksum: str) -> Deploy:
    """The ``get_url`` + ``unarchive`` + ``copy`` pair from the GitHub path.

    ``files.unarchive`` fetches the tarball control-side and unpacks it under
    ``caddy_home`` (deviation D4), gated by ``creates=<home>/caddy`` (the
    ``github-extract.yml`` second variant). No ``mode`` is passed (deviation
    D5). The ``files.copy`` that installs the binary ``0755`` is the task that
    notifies ``Restart caddy``.
    """
    url = download_url(version, hv.os, arch)
    staged = f"{hv.home}/caddy"

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.unarchive,
            name="Download and unarchive the Caddy release.",
            src=url,
            dest=hv.home,
            creates=staged,
            checksum=checksum,
            sudo=True,
        )
        yield op(
            files.copy,
            name=COPY_NAME,
            src=staged,
            dest=bin_path(hv),
            mode="0755",
            overwrite=True,
            sudo=True,
        )

    return deploy


def configure(hv: CaddyVars, systemd_version: int, write_config: bool) -> Deploy:
    """The directories, the ``Caddyfile``, the unit file and the service task.

    ``write_config`` folds the role's ``when: caddy_config_update or not exists``
    (resolved in the body through a ``fact(FileExists)`` barrier): a false value
    emits no config request, so an operator-edited ``Caddyfile`` survives. The
    unit renders from the probed systemd version (deviation D11); the final
    ``systemd.service`` both starts and enables the unit (folding the task that
    followed ``flush_handlers``) with the state-gated ``daemon_reload``.
    """
    unit = render_unit(hv, systemd_version)
    unit_path = f"/etc/systemd/system/{hv.service_name}"
    config_path = f"{hv.conf_dir}/{hv.conf_filename}"

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for directory, mode in (
            (hv.conf_dir, "0770"),
            (hv.certs_dir, "0770"),
            (hv.log_dir, "0775"),
        ):
            yield op(
                files.directory,
                name=f"Ensure {directory} exists.",
                path=directory,
                user=hv.user,
                group=hv.user,
                mode=mode,
                sudo=True,
            )
        if write_config:
            yield op(
                files.install,
                name=CONFIG_NAME,
                content=hv.config,
                dest=config_path,
                user=hv.user,
                group=hv.user,
                mode="0640",
                sudo=True,
            )
        yield op(
            files.install,
            name=UNIT_NAME,
            content=unit,
            dest=unit_path,
            user="root",
            group="root",
            mode="0644",
            sudo=True,
        )
        yield op(
            systemd.service,
            name="Ensure Caddy is running and enabled at boot.",
            service=hv.service_name,
            running=True,
            enabled=True,
            daemon_reload=True,
            sudo=True,
        )

    return deploy


# --- the factory --------------------------------------------------------------


def caddy(v: VarsSet[CaddyVars]) -> Deploy:
    """Install and run Caddy from the GitHub releases on Ubuntu and RedHat hosts.

    Args:
        v: The role's resolved variables, one :class:`CaddyVars` per host
            (``resolve_vars(CaddyVars, "caddy", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. Publishes nothing, so the
        generator returns ``None``; a composing role sequences it with
        ``yield from scoped("caddy", caddy(v))(host)``.

    Raises:
        ValueError: A role variable is invalid (raised by pydantic while the
            variables are resolved), ``packages`` is non-empty (the custom-build
            path, deviation D1), the releases API answers with no usable
            ``tag_name``, ``systemctl --version`` is unparseable, or the release
            checksums file has no line for the chosen archive.
        OSError: A control-side fetch (the releases API or the checksums file)
            cannot reach GitHub; the role's retries are not reproduced
            (deviation D9).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # -- the reads ahead of the change half, each closing a wave --
        machine = yield fact(server.Arch)
        arch = go_arch_for(machine)

        # preflight.yml: ``systemctl --version`` feeds the unit template branch.
        sysd = yield act(
            Shell, command="systemctl --version", name="Get the systemd version."
        )
        systemd_version = parse_systemd_version(sysd["stdout"])

        # github-url.yml: an empty version means the newest release.
        version = hv.version
        if not version:
            api = yield control(
                files.fetch_url,
                LATEST_RELEASE_API_URL,
                preview='{"tag_name": "v2.0.0"}',
            )
            version = parse_release_tag(api)

        # D3: the update probe decides whether the download half runs at all.
        probe = yield act(
            Shell, command=version_command(hv), name="Check the current Caddy version."
        )
        need_download = version not in probe["stdout"]

        # D2/config gate: only (re)write the Caddyfile when allowed or missing.
        config_path = f"{hv.conf_dir}/{hv.conf_filename}"
        config_exists = yield fact(FileExists, path=config_path)
        write_config = hv.config_update or not config_exists

        # D4: fetch and parse the sha512 pin only when a download is needed.
        checksum = ""
        if need_download:
            archive = f"caddy_{version}_{hv.os}_{arch}.tar.gz"
            text = yield control(
                files.fetch_url,
                checksum_url(version, hv.os),
                preview=f"{'0' * 128}  caddy_{version}_{hv.os}_{arch}.tar.gz\n",
            )
            checksum = parse_checksum(text, archive)

        # -- the single change wave (its notifying names feed the handlers) --
        if hv.setcap:
            yield from prerequisites(hv, host.family)(host)
        yield op(
            server.user,
            name="Create the Caddy service account.",
            user=hv.user,
            system=True,
            create_home=True,
            home=hv.home,
            sudo=True,
        )
        if need_download:
            yield from download(hv, version, arch, checksum)(host)
        yield from configure(hv, systemd_version, write_config)(host)

        # The checkpoint *is* the notify: it closes the change wave and nothing
        # may be yielded between the ops and it (rule 4). Two handlers read it.
        wave_report = yield checkpoint("configure done")
        yield from service_handler(
            changed_hosts(wave_report, RESTART_NOTIFYING),
            (hv.service_name,),
            action="restarted",
            daemon_reload=True,
            name=RESTART_HANDLER,
        )(host)
        yield from service_handler(
            changed_hosts(wave_report, RELOAD_NOTIFYING),
            (hv.service_name,),
            action="reloaded",
            name=RELOAD_HANDLER,
        )(host)

        # D6: setcap as an idempotent act pair, after the service is up.
        if hv.setcap:
            cap = yield act(
                Shell, command=f"getcap {bin_path(hv)}", name="Read Caddy capabilities."
            )
            if CAPABILITY not in cap["stdout"]:
                yield act(
                    Shell,
                    command=f"setcap {CAPABILITY_SPEC} {bin_path(hv)}",
                    name="Grant Caddy the net-bind capability.",
                    sudo=True,
                )

    return deploy


__all__ = [
    "CaddyVars",
    "caddy",
]
