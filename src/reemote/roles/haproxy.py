# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The HAProxy role (migrated from ``geerlingguy.haproxy``).
#
# Installs and configures HAProxy on Ubuntu and RHEL-family hosts: the one
# ``haproxy`` package, the Debian ``ENABLED=1`` line the play wrote into
# ``/etc/default/haproxy``, the rendered ``/etc/haproxy/haproxy.cfg`` validated
# by ``haproxy -c`` itself, the unit started and enabled at boot, and the role's
# single ``restart haproxy`` handler. :func:`haproxy` is the whole task list --
# ``tasks/main.yml`` plus ``handlers/main.yml`` -- and the role's variables are
# :class:`HaproxyVars`, bound from the inventory entry's ``haproxy`` role mapping
# by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family. ``meta/main.yml``
# names only Ubuntu (and only up to xenial), but the README leads with "Installs
# HAProxy on RedHat/CentOS and Debian/Ubuntu Linux servers", the CI matrix is
# ``rockylinux9``/``ubuntu2404``, and the role's single family-specific task is
# gated on ``ansible_facts.os_family == 'Debian'`` -- so the two families
# upstream actually runs are the two here (D1). There is no Alpine: no apk
# reference, no openrc task, no Alpine image in the matrix and no
# ``vars/Alpine.yml`` anywhere in the role. A host outside both families returns
# before its first ``yield`` -- no requests, no barriers, no log lines.
#
# The stream carries four waves on a fresh Ubuntu host and three on a converged
# one; RedHat is one wave shorter on both passes because it never takes the
# ``/etc/default/haproxy`` read (D4). Design doc section 5.7.
#
# 0. :func:`install` -- the package on the family's own manager, closed by the
#    Ubuntu-only ``fact(FileExists)`` read that reproduces the ``lineinfile``
#    task's ``create: no`` (D4).
# 1. ``act(Shell, "haproxy -v")`` -- the ``register``ed version probe, run after
#    the install because it reads the binary the install landed (D5).
# 2. :func:`configure` -- the gated ``ENABLED=1`` edit, the rendered config
#    installed behind its validator, that file's mode companion, and the
#    service state, closed by ``checkpoint("configure done")``.
# 3. :func:`handler` -- ``Restart haproxy (handler)``, only on the hosts the
#    notification selected. A converged host notifies nobody, the wave holds no
#    records, and the driver never appends it.
#
# A ``dry`` preview stops at the first barrier, so it shows the install request
# and parks on ``barrier: FileExists -> unknown until run`` (Ubuntu) or
# ``barrier: haproxy -v -> unknown until run`` (RedHat) -- the config wave it
# cannot yet build is deliberately not faked (§16.6).
#
# :func:`haproxy` returns ``None``: no composing role in the corpus consumes an
# output, so there is no outputs dataclass (§17.2).
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the host-family guard is the body's opening ``if``, not a ``when=`` on
#   every request; upstream's ``Debian`` family is answered by reemote's
#   ``"Ubuntu"``, whose inventory name covers Debian too, and Alpine -- which
#   upstream never supported -- is dropped by that guard.
# * D2: the generic ``ansible.builtin.package`` task becomes one request on the
#   family's own manager, ``apt.packages`` on Ubuntu and ``dnf.packages`` on
#   RedHat, chosen from a frozen table. ``host.family`` is inventory data, so no
#   ``LinuxDistribution`` fact barrier is needed. Neither family gets a cache
#   refresh: upstream has no ``apt: update_cache`` task.
# * D3: the template reads ``ansible_facts.os_family`` for its Debian
#   ``errorfile`` block. That lookup is answered from the same frozen table as
#   D2 -- :attr:`FamilyProfile.os_family` carries Ansible's spelling -- so the
#   bundled template stays byte-identical to upstream's file instead of having
#   its gate rewritten.
# * D4: ``lineinfile`` defaults to ``create: no``, so on a host with no
#   ``/etc/default/haproxy`` -- which is what recent Debian and Ubuntu haproxy
#   packages ship -- the task was a silent no-op. An unconditional
#   :func:`~reemote.modules.files.transform` would *create* that file, so the
#   task's existence question is asked in the stream: one
#   ``fact(FileExists, path="/etc/default/haproxy")`` barrier, taken only on the
#   apt family, and the edit is emitted only when the file is there. That read
#   is the one Ansible task the role took for free and the reason Ubuntu carries
#   an extra wave.
# * D5: ``command: haproxy -v`` plus ``register`` plus ``set_fact`` becomes an
#   ``act(Shell)`` barrier whose ``Result`` the body interprets. A non-zero exit
#   -- Ansible's failed task -- and a first line the role's own
#   ``^HA-?Proxy version (\\d+(\\.\\d+)*)`` regex cannot read both raise
#   :class:`ValueError` before a request is built: the ``version`` test the
#   template applies to that string is Ansible's, and it rejects a non-version.
# * D6: the ``template`` task becomes a control-side Jinja2 render of upstream's
#   ``templates/haproxy.cfg.j2`` -- embedded verbatim, rendered with
#   :func:`~reemote.roles._render.jinja2_environment` plus the Ansible-only
#   ``version`` test -- handed to :func:`~reemote.modules.files.install` with
#   ``mode="0644"`` and ``validate="haproxy -f {spool} -c -q"``, the exact form
#   of the task's ``validate: haproxy -f %s -c -q``: the spooled file is checked
#   elevated and a non-zero exit aborts before the target is touched.
#   ``haproxy_template`` keeps its meaning the way the nginx role's does: the
#   bundled name renders the embedded text, any other value is a controller-side
#   path read here. Rendering is why this role needs ``reemote[templates]``.
# * D7: :func:`~reemote.modules.files.install` is content-idempotent -- a
#   mode-only drift does not re-install -- while Ansible's ``check_file_attrs``
#   counted one as ``changed`` and queued the handler. A paired
#   :func:`~reemote.modules.files.file` request converges the ``0644`` the task
#   asserts, and it notifies for the same reason.
# * D8: ``service: name=haproxy state=started enabled=yes`` becomes
#   :func:`~reemote.modules.systemd.service`, whose fact-gated ``running`` and
#   ``enabled`` pair is the same assertion; both families ship systemd and
#   reemote models no SysV fallback. Upstream has no ``haproxy_service_state``
#   variable, so this role has no ``service_state`` field either -- the task was
#   unconditional, and it stays so.
# * D9: the handler's ``notify`` flush is an in-stream checkpoint. The config
#   install and its mode companion are :func:`notifying_names`; the install, the
#   ``ENABLED=1`` edit and the service task carry no ``notify`` upstream, so
#   their names stay out of the set. The handler has no ``when:`` of its own.
# """

import re
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts, restart_handler
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..modules.files import FileExists
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, fact

# --- role constants (defaults/main.yml, both target families) ----------------

#: The one package the role installs, on both families.
PACKAGE = "haproxy"

#: The unit both the service task and the handler act on -- no instance name,
#: and no unit file of this role's own, so no ``daemon_reload`` anywhere.
DAEMON = "haproxy"

#: The file the ``template`` task writes. HAProxy ships it empty on neither
#: family: the install creates it, and this role owns its content from then on.
CONFIG_FILE = "/etc/haproxy/haproxy.cfg"

#: The ``mode: 0644`` the same task asserts (D7).
CONFIG_MODE = "0644"

#: ``/etc/default/haproxy`` -- the Debian-family sysv(8) fragment the role's
#: ``lineinfile`` task edits, and the file a modern haproxy package may not ship
#: at all (D4). The task is gated off on RedHat, where the equivalent lives in
#: ``/etc/sysconfig/haproxy`` and upstream never touches it.
DEFAULTS_FILE = "/etc/default/haproxy"

#: The task's ``line: "ENABLED=1"`` and ``regexp: "^ENABLED.+$"`` (D4).
ENABLED_LINE = "ENABLED=1"
ENABLED_REGEXP = "^ENABLED.+$"

#: ``command: haproxy -v`` -- run unprivileged, as upstream runs it. The probe
#: reads the binary the install wave just landed, which is what puts it after
#: that wave and before the config render.
PROBE_COMMAND = "haproxy -v"

#: The task's ``validate: haproxy -f %s -c -q``, in the install hook's
#: placeholder spelling (D6).
VALIDATE = "haproxy -f {spool} -c -q"

#: The upstream template's own name; :attr:`HaproxyVars.template` holding it
#: renders the text embedded below, anything else is a controller-side path.
BUNDLED_TEMPLATE = "haproxy.cfg.j2"

#: The handler's notification read: the checkpoint that closes the play's task
#: list, whose report answers ``notify: restart haproxy``.
CONFIG_CHECKPOINT = "configure done"

#: The install task's name; it never notifies, so it stays out of
#: :func:`notifying_names` (D9).
INSTALL_NAME = "Ensure HAProxy is installed."

#: The Debian-only ``lineinfile`` task's name. No ``notify`` upstream, so not
#: notifying (D9).
ENABLED_NAME = "Ensure HAProxy is enabled (so init script will start it on Debian)."

#: The ``template`` task's name -- the one task that does notify.
CONFIG_NAME = "Copy HAProxy configuration in place."

#: The paired mode companion of the ``template`` task (D7). Named -- and
#: notifying -- because Ansible counted a mode-only difference as ``changed``
#: and queued the restart handler on it.
MODE_NAME = "Ensure HAProxy configuration mode."

#: The service task's name; no ``notify`` upstream, so not notifying.
SERVICE_NAME = "Ensure HAProxy is started and enabled on boot."

#: The role's own ``set_fact`` regex, carried over verbatim (D5). Ansible
#: applies it to ``stdout_lines[0]`` with no ``MULTILINE``, so ``^`` anchors on
#: that first line alone.
VERSION_PATTERN = re.compile(r"^HA-?Proxy version (\d+(\.\d+)*)")

#: ``templates/haproxy.cfg.j2``, carried over verbatim (D6). Rendered
#: control-side by :func:`render_config` through
#: :func:`~reemote.roles._render.jinja2_environment` -- Ansible's whitespace
#: defaults, ``trim_blocks`` included -- with the ``version`` test the
#: ``haproxy_version is version('1.4', '<=')`` line asks for registered on the
#: environment, which is what makes the output byte-identical to an Ansible
#: render of the same variables. The one lookup the file makes that is not a
#: role variable is ``ansible_facts.os_family``, answered from
#: :attr:`FamilyProfile.os_family` (D3) rather than by rewriting the gate.
TEMPLATE = """global
  log /dev/log  local0
  log /dev/log  local1 notice
{% if haproxy_socket != '' %}
  stats socket {{ haproxy_socket }} level admin
{% endif %}
{% if haproxy_chroot != '' %}
  chroot {{ haproxy_chroot }}
{% endif %}
  user {{ haproxy_user }}
  group {{ haproxy_group }}
  daemon
{% for global_var in haproxy_global_vars %}
  {{ global_var }}
{% endfor %}

defaults
  log global
  mode  http
  option  httplog
  option  dontlognull
{% if haproxy_version is version('1.4', '<=') %}
        contimeout {{ haproxy_connect_timeout }}
        clitimeout {{ haproxy_client_timeout }}
        srvtimeout {{ haproxy_server_timeout }}
{% else %}
        timeout connect {{ haproxy_connect_timeout }}
        timeout client {{ haproxy_client_timeout }}
        timeout server {{ haproxy_server_timeout }}
{% endif %}
{% if ansible_facts.os_family == 'Debian' %}
  errorfile 400 /etc/haproxy/errors/400.http
  errorfile 403 /etc/haproxy/errors/403.http
  errorfile 408 /etc/haproxy/errors/408.http
  errorfile 500 /etc/haproxy/errors/500.http
  errorfile 502 /etc/haproxy/errors/502.http
  errorfile 503 /etc/haproxy/errors/503.http
  errorfile 504 /etc/haproxy/errors/504.http
{% endif %}

frontend {{ haproxy_frontend_name }}
    bind {{ haproxy_frontend_bind_address }}:{{ haproxy_frontend_port }}
    mode {{ haproxy_frontend_mode }}
    default_backend {{ haproxy_backend_name }}

backend {{ haproxy_backend_name }}
    mode {{ haproxy_backend_mode }}
    balance {{ haproxy_backend_balance_method }}
    option forwardfor
{% if haproxy_backend_httpchk != '' %}
    option httpchk {{ haproxy_backend_httpchk }}
{% endif %}
    cookie SERVERID insert indirect
{% for backend in haproxy_backend_servers %}
    server {{ backend.name }} {{ backend.address }} cookie {{ backend.name }} check
{% endfor %}
"""


class BackendServer(BaseModel):
    """One ``haproxy_backend_servers`` item: the template's ``backend`` loop var.

    Upstream's list items are plain ``{name, address}`` mappings, so the model
    is dumped back to a dict for the render context and the template's
    ``backend.name`` lookup behaves exactly as it did under Ansible.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``name``: the ``server`` line's name, and its ``cookie`` value.
    name: str
    #: ``address``: the ``host:port`` the front-end balances toward.
    address: str


class HaproxyVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``haproxy`` role mapping, so ``backend_servers`` there
    sets :attr:`backend_servers`. Every upstream default is carried over,
    including the two sentinels that switch template blocks off: an empty
    :attr:`socket` drops the ``stats socket`` line and an empty :attr:`chroot`
    the ``chroot`` line, and an empty :attr:`backend_httpchk` drops the
    ``option httpchk`` line.

    :attr:`backend_httpchk` keeps upstream's literal backslashes: the YAML
    default is *single*-quoted, so ``\\r\\n`` reaches HAProxy as two
    two-character escapes for its own parser to expand, never as a real line
    break. Sequences are ``tuple``, never ``list``: the model is frozen and
    hashable, and a value that reaches :func:`~reemote.core.op` must hash
    (design doc section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``haproxy_socket``: the ``stats socket`` path, ``""`` to drop the line.
    socket: str = "/var/lib/haproxy/stats"
    #: ``haproxy_chroot``: the ``chroot`` path, ``""`` to drop the line.
    chroot: str = "/var/lib/haproxy"
    #: ``haproxy_user`` / ``haproxy_group``: the daemon's credentials.
    user: str = "haproxy"
    group: str = "haproxy"

    # --- frontend ----------------------------------------------------------
    #: ``haproxy_frontend_name`` / ``_bind_address`` / ``_port`` / ``_mode``.
    frontend_name: str = "hafrontend"
    frontend_bind_address: str = "*"
    frontend_port: int = 80
    frontend_mode: str = "http"

    # --- backend -----------------------------------------------------------
    #: ``haproxy_backend_name`` / ``_mode`` / ``_balance_method``.
    backend_name: str = "habackend"
    backend_mode: str = "http"
    backend_balance_method: str = "roundrobin"
    #: ``haproxy_backend_httpchk``: the literal text after ``option httpchk``,
    #: ``""`` to drop the line (D-note in the class docstring keeps the
    #: backslashes literal).
    backend_httpchk: str = r"HEAD / HTTP/1.1\r\nHost:localhost"
    #: ``haproxy_backend_servers``: the ``server`` lines, in list order.
    backend_servers: tuple[BackendServer, ...] = ()

    # --- global section ----------------------------------------------------
    #: ``haproxy_global_vars``: extra lines appended to the ``global`` block.
    global_vars: tuple[str, ...] = ()

    # --- timeouts ----------------------------------------------------------
    #: ``haproxy_connect_timeout`` / ``_client_timeout`` / ``_server_timeout``,
    #: spelled ``contimeout``/``clitimeout``/``srvtimeout`` below 1.5 (D5).
    connect_timeout: int = 5000
    client_timeout: int = 50000
    server_timeout: int = 50000

    # --- template ----------------------------------------------------------
    #: ``haproxy_template``: the bundled name, or a controller-side path (D6).
    template: str = BUNDLED_TEMPLATE


@dataclass(frozen=True)
class FamilyProfile:
    """One family's whole per-family table.

    The role ships no ``vars/<Family>.yml`` and no ``include_vars`` dispatch:
    the package name, the config path and the timeouts are the same everywhere,
    so what is left is which manager installs the package (D2) and what
    ``ansible_facts.os_family`` answers for the template's Debian ``errorfile``
    block (D3).
    """

    installer: Callable[..., Any]
    os_family: str


#: The two supported families; anything else (Alpine) never reaches a request
#: (D1). ``os_family`` is Ansible's spelling, which the bundled template compares.
FAMILIES: dict[str, FamilyProfile] = {
    "Ubuntu": FamilyProfile(installer=apt.packages, os_family="Debian"),
    "RedHat": FamilyProfile(installer=dnf.packages, os_family="RedHat"),
}


@dataclass(frozen=True)
class HaproxyPlan:
    """One host's resolved targets, built by :func:`configure_plan`.

    Every read the stream takes -- the family, the ``ENABLED=1`` gate, the
    probed version -- is answered before the config wave is built, so
    :func:`configure` is a pure function of this one frozen object, and the
    rendered text is computed exactly once per host.
    """

    installer: Callable[..., Any]
    daemon: str
    config_file: str
    edit_enabled: bool
    config_content: str


# --- pure helpers ------------------------------------------------------------


def version_operands(text: Any) -> tuple[int, ...]:
    """The numeric tuple of a version string, dotted/underscored/dashed alike.

    ``haproxy_version`` is compared against the template's ``'1.4'`` literal;
    Ansible's own comparison is ``LooseVersion``-based, and for these inputs a
    plain tuple of ints -- zero-padded left to right -- gives the same verdict.
    """
    parts = str(text).replace("_", ".").replace("-", ".").split(".")
    return tuple(int(part) for part in parts if part.isdigit())


#: The operators the ``version`` test can be asked for.
VERSION_COMPARATORS: dict[str, Callable[[tuple[int, ...], tuple[int, ...]], bool]] = {
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "ge": lambda a, b: a >= b,
    "le": lambda a, b: a <= b,
    "gt": lambda a, b: a > b,
    "lt": lambda a, b: a < b,
}


def version_compare(value: Any, comparison: Any, eqln: str = ">=") -> bool:
    """Ansible's ``version`` test, restricted to numeric versions (D5).

    Raises:
        ValueError: An unknown comparison operator -- the template's own typo,
            surfaced rather than silently rendering the wrong branch.
    """
    try:
        compare = VERSION_COMPARATORS[eqln]
    except KeyError:
        raise ValueError(f"unknown version comparison operator {eqln!r}") from None
    left, right = version_operands(value), version_operands(comparison)
    width = max(len(left), len(right))
    return compare(
        left + (0,) * (width - len(left)),
        right + (0,) * (width - len(right)),
    )


def parse_haproxy_version(stdout: str) -> str:
    """The role's ``regex_replace`` on ``stdout_lines[0]``, as a parse.

    Ansible's ``set_fact`` kept only the leading ``\\d+(\\.\\d+)*`` of the first
    ``haproxy -v`` line -- ``HA-Proxy version 1.5.18 2016/12/10`` and
    ``HAProxy version 2.9.5-1ubuntu3 2024/01/01`` both yield their number, and
    the optional ``-`` is upstream's own allowance for the newer banner.

    Raises:
        ValueError: No first line, or one the pattern cannot read. Ansible's
            ``regex_replace`` returned the line unchanged in that case and its
            ``version`` test then rejected the value, so the play failed;
            failing here, before the config is rendered, is the same outcome.
    """
    lines = stdout.splitlines()
    first = lines[0].strip() if lines else ""
    match = VERSION_PATTERN.match(first)
    if match is None:
        raise ValueError(
            f"cannot read a HAProxy version from the probe's first line {first!r}"
        )
    return match.group(1)


def enable_haproxy(current: str | None) -> str:
    """The ``lineinfile {regexp, line}`` pair behind the Debian ``ENABLED=1``.

    A module-level function rather than a closure, which is what
    :func:`~reemote.modules.files.transform` asks of a stable, hashable,
    idempotent transform. Ansible's module keeps the *last* line matching the
    regexp -- here ``^ENABLED.+$``, so a commented-out ``#ENABLED=0`` is not a
    match and the line is appended -- and writes nothing when the exact line is
    already there. ``None`` cannot reach this transform: the caller emits the
    request only when the ``FileExists`` read answered that the file is there
    (D4).
    """
    pattern = re.compile(ENABLED_REGEXP)
    text = current or ""
    lines = text.splitlines()
    last = None
    for index, candidate in enumerate(lines):
        if pattern.search(candidate):
            last = index
    if last is not None:
        if lines[last] == ENABLED_LINE:
            return text
        lines[last] = ENABLED_LINE
    else:
        lines.append(ENABLED_LINE)
    return "\n".join(lines) + "\n"


def _template_environment() -> Any:
    """A Jinja2 environment whose ``DictLoader`` carries the bundled template.

    The loader is the ``haproxy_template`` override mechanism (D6): a name
    holding anything else is a controller-side path read by
    :func:`_load_template`, and a custom template that pulls the bundled one in
    -- ``{% include "haproxy.cfg.j2" %}`` or an ``extends`` of its blocks --
    resolves that name against this loader. The
    ``Environment`` settings come from
    :func:`~reemote.roles._render.jinja2_environment`, so the whitespace and
    ``StrictUndefined`` choices stay identical across the rendering roles. The
    jinja2 import lives inside this function so ``import reemote.roles`` stays
    clean without the ``reemote[templates]`` extra (§17.4).
    """
    from ._render import jinja2, jinja2_environment

    env = jinja2_environment(loader=jinja2.DictLoader({BUNDLED_TEMPLATE: TEMPLATE}))
    # ``haproxy_version is version('1.4', '<=')`` is an Ansible *test*; plain
    # Jinja2 ships no ``version``, so the role supplies its own (D5).
    env.tests["version"] = version_compare
    return env


def _load_template(environment: Any, name: str) -> Any:
    """The bundled template by name, or a controller-side path read here.

    A custom template is a control-machine path, read in the render step (never
    inside a deploy body); the bundled name needs no filesystem read.
    """
    if name == BUNDLED_TEMPLATE:
        return environment.get_template(name)
    return environment.from_string(Path(name).read_text(encoding="utf-8"))


def render_config(v: HaproxyVars, os_family: str, version: str) -> str:
    """``templates/haproxy.cfg.j2``, pre-rendered control-side (D6).

    ``os_family`` is Ansible's name for the host's family (D3) and ``version``
    the number the ``haproxy -v`` barrier produced (D5); everything else is
    :class:`HaproxyVars` under the variable names the template reads. Backend
    servers are dumped back to dicts, as upstream's ``with_items`` handed them
    over.
    """
    environment = _template_environment()
    template = _load_template(environment, v.template)
    return template.render(
        ansible_facts={"os_family": os_family},
        haproxy_socket=v.socket,
        haproxy_chroot=v.chroot,
        haproxy_user=v.user,
        haproxy_group=v.group,
        haproxy_global_vars=v.global_vars,
        haproxy_version=version,
        haproxy_connect_timeout=v.connect_timeout,
        haproxy_client_timeout=v.client_timeout,
        haproxy_server_timeout=v.server_timeout,
        haproxy_frontend_name=v.frontend_name,
        haproxy_frontend_bind_address=v.frontend_bind_address,
        haproxy_frontend_port=v.frontend_port,
        haproxy_frontend_mode=v.frontend_mode,
        haproxy_backend_name=v.backend_name,
        haproxy_backend_mode=v.backend_mode,
        haproxy_backend_balance_method=v.backend_balance_method,
        haproxy_backend_httpchk=v.backend_httpchk,
        haproxy_backend_servers=[
            server.model_dump() for server in v.backend_servers
        ],
    )


def configure_plan(
    v: HaproxyVars, family: str, version: str, edit_enabled: bool
) -> HaproxyPlan:
    """Render the config and freeze the reads the configure stage needs.

    Control-side work performed inside the body, after both barriers answered:
    the probed ``version`` selects the timeout spelling, ``family`` answers the
    template's Debian lookup, and ``edit_enabled`` is the ``create: no`` read
    (D4) -- an Ubuntu host without ``/etc/default/haproxy`` gets no edit.
    """
    profile = FAMILIES[family]
    return HaproxyPlan(
        installer=profile.installer,
        daemon=DAEMON,
        config_file=CONFIG_FILE,
        edit_enabled=edit_enabled and family == "Ubuntu",
        config_content=render_config(v, profile.os_family, version),
    )


def notifying_names(plan: HaproxyPlan) -> tuple[str, ...]:
    """Every request name that queues ``restart haproxy``.

    The ``template`` task and its mode companion (D7). The install, the
    ``ENABLED=1`` edit and the service task have no ``notify`` upstream, so
    their names are deliberately absent -- which is why a host whose only change
    is the Debian ``ENABLED`` line converges without a restart wave.
    """
    return (CONFIG_NAME, MODE_NAME)


# --- helper deploys ----------------------------------------------------------


def install(profile: FamilyProfile) -> Deploy:
    """``tasks/main.yml`` task 1: the package, on the family's manager (D2).

    Both managers are fact-gated on their installed-packages read, so the
    request reports ``changed`` only when HAProxy really installs -- and it
    never notifies, so an install on its own does not restart anything (D9).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            profile.installer,
            name=INSTALL_NAME,
            packages=(PACKAGE,),
            sudo=True,
        )

    return deploy


def configure(plan: HaproxyPlan) -> Deploy:
    """``tasks/main.yml`` tasks 2, 5 and 6, in the play's order.

    The gated ``ENABLED=1`` edit first (D4), then the rendered config installed
    behind ``haproxy -c`` (D6) with the :func:`~reemote.modules.files.file`
    companion that converges the ``mode: 0644`` the same task asserts (D7), then
    the unit's running and enabled state (D8). Only the last two notify.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if plan.edit_enabled:
            yield op(
                files.transform,
                name=ENABLED_NAME,
                path=DEFAULTS_FILE,
                transform=enable_haproxy,
                sudo=True,
            )
        yield op(
            files.install,
            name=CONFIG_NAME,
            content=plan.config_content,
            dest=plan.config_file,
            mode=CONFIG_MODE,
            validate=VALIDATE,
            sudo=True,
        )
        yield op(
            files.file,
            name=MODE_NAME,
            path=plan.config_file,
            mode=CONFIG_MODE,
            sudo=True,
        )
        yield op(
            systemd.service,
            name=SERVICE_NAME,
            service=plan.daemon,
            running=True,
            enabled=True,
            sudo=True,
        )

    return deploy


def handler(plan: HaproxyPlan, notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart haproxy``.

    A ``service``-bodied handler, so the :func:`~reemote.handlers.restart_handler`
    factory applies. It carries no ``when:`` gate (D9), and an empty
    ``notified`` set yields no request -- the converged no-op Ansible's
    un-notified handler gives for free. ``restarted`` always reports changed,
    faithful to Ansible.
    """
    return restart_handler(notified, plan.daemon)


# --- the role ----------------------------------------------------------------


def haproxy(v: VarsSet[HaproxyVars]) -> Deploy:
    """Install and configure HAProxy on Ubuntu and RedHat hosts, and run its handler.

    Args:
        v: The role's resolved variables, one :class:`HaproxyVars` per host
            (``resolve_vars(HaproxyVars, "haproxy", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns ``None`` for every
        host it runs -- no composing role in the corpus consumes an output
        (§17.2).

    Raises:
        ValueError: The version probe exited non-zero, or its banner holds no
            version the template's ``version`` test can compare; or a role
            variable is invalid, which
            :func:`~reemote.rolevars.resolve_vars` reports while the inventory
            is resolved. Both probe failures arrive after the install wave
            applied and before any config request is built, so nothing is
            half-configured.
        CommandError: A request of the wave fails on the host -- a refused
            ``apt-get install haproxy``, a ``haproxy -c`` that rejects the
            rendered file, a ``systemctl`` the unit refuses. The driver
            propagates the typed error (with ``HostConnectionError`` and
            ``PrivilegeError`` for the transport and privilege failures) and
            closes every host in its own ``finally``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        profile = FAMILIES.get(host.family)
        if profile is None:
            return None

        # Wave 0: the package, then the Debian ``create: no`` read. The read
        # belongs after the install -- the package is what owns the file (D4) --
        # and RedHat never takes it.
        yield from install(profile)(host)
        edit_enabled = False
        if host.family == "Ubuntu":
            edit_enabled = yield fact(FileExists, path=DEFAULTS_FILE)

        # Wave 1: the ``register``ed version probe. An ``act`` barrier because
        # the play ran a command and read its stdout; a non-zero exit is data,
        # and the body turns it back into the failure Ansible reported (D5).
        result = yield act(Shell, command=PROBE_COMMAND, name=PROBE_COMMAND)
        if result["exit_status"] != 0:
            raise ValueError(
                f"{host.name}: {PROBE_COMMAND} failed with exit status "
                f"{result['exit_status']}: {result['stderr'].strip()}"
            )
        version = parse_haproxy_version(result["stdout"])

        # Wave 2: the gated edit, the validated config and its mode, the unit,
        # closed by the checkpoint the handler reads.
        plan = configure_plan(hv, host.family, version, edit_enabled)
        yield from configure(plan)(host)
        report = yield checkpoint(CONFIG_CHECKPOINT)

        # Wave 3 (conditional): the restart, only on the hosts a notifying
        # request changed. On a converged host the set is empty, no request is
        # built and the wave is never appended -- one wave fewer on the rerun.
        notified = changed_hosts(report, notifying_names(plan))
        yield from handler(plan, notified)(host)

        return None

    return deploy


__all__ = ["HaproxyVars", "haproxy"]
