# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The systemd-networkd role (migrated from ``openstack/ansible-role-systemd_networkd``).

Writes systemd-networkd unit files -- ``.netdev``, ``.link`` and ``.network``
documents -- plus the optional ``systemd-resolved`` configuration, and drives the
role's handlers, on Ubuntu and RedHat hosts the way its ``tasks/main.yml`` and
``handlers/main.yml`` do. :func:`systemd_networkd` is the whole task list plus its
handler fan-in, and :class:`SystemdNetworkdVars` is ``defaults/main.yml`` together
with ``vars/main.yml`` and the frozen ``vars/ubuntu.yml``/``vars/redhat-*.yml``
tables, bound from the inventory entry's ``systemd_networkd`` role mapping by
:func:`~reemote.rolevars.resolve_vars`.

Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families, the upstream
role's platforms (its ``meta/main.yml`` names Debian, Ubuntu and EL). The role's
``include_vars`` ``first_found`` dispatch collapses to the two frozen constant
tables below, selected by the body's ``host.family`` switch, and an off-target
host returns before its first ``yield``, emitting no requests, no barriers and no
log lines at all.

The unit files themselves are the corpus's ``systemd_networkd`` module's job:
each write is one :func:`~reemote.modules.systemd_networkd.network_unit` request,
which compares the whole file byte for byte and installs it through the
spool-and-install family under ``/etc/systemd/network``. The unit text is rendered
**control-side as plain Python** -- no Jinja2 and so no ``reemote[templates]``
extra -- mirroring ``examples/articles/systemd_networkd`` and the ``php``/``nfs``
roles. The template's address/CIDR logic is reproduced with :mod:`ipaddress`.

The stream is **two waves**, plus one more when a link file changed and
``update-initramfs`` is due:

0. :func:`configure` -- the distro packages, the ``/etc/systemd/network``
   directory, the resolved configuration and every netdev/link/network unit,
   closed by ``checkpoint("configure done")``. That checkpoint is where the
   role's four ``notify:`` lines and its ``meta: flush_handlers`` land.
1 the handlers, in the order ``handlers/main.yml`` declares them: the
   ``Ensure required services are running`` listener (dbus and the two udev
   units started, enabled and unmasked), the opt-in ``Restart
   systemd-networkd``/``Restart systemd-udev`` pair (both gated on
   :attr:`SystemdNetworkdVars.run_networkd`), ``Restart systemd-resolved`` and,
   for a changed link file, ``Update initramfs``. The initramfs step opens its
   own wave: its ``systemd-detect-virt --container`` :func:`~reemote.stages.act`
   barrier must resolve before the command request is built, so a host with a
   changed link parks one wave deeper than one without (see D2).

Each handler is gated on the checkpoint's report through
:func:`~reemote.handlers.changed_hosts`, so a converged re-run notifies nobody:
no config request changes, the notified set is empty, and every handler deploy
yields nothing.

:func:`systemd_networkd` returns ``None`` on every path, including the family
guard's: no composing role consumes outputs from this one.

Deviations from the Ansible role, all deliberate:

* D1: four opt-in branches of the upstream role are out of scope for this
  migration (agreed at the default path): ``systemd_interface_cleanup`` (the
  ``find``/remove sweep of prefixed files), ``systemd_networkd_disable_network_manager``
  (the RedHat NetworkManager stop/disable/mask block), the
  ``network_overrides_only``/``static_routes``/``routing_rules`` ``.network.d``
  drop-in tree (``overrides.conf``/``routes.conf``/``rules.conf``) and the
  RedHat-only EPEL ``rpm_key``/``yum_repository`` install. The role installs the
  family's default packages and writes only the top-level ``.network``/
  ``.netdev``/``.link`` files. A per-network ``config_overrides``/
  ``link_config_overrides`` INI merge is carried as an accepted-but-ignored key,
  since the drop-in feature that made it interesting is scoped out.
* D2: the ``Update initramfs`` handler's ``ansible_facts['virtualization_type']``
  not-container gate becomes an ``act(Shell, "systemd-detect-virt --container")``
  barrier, because reemote ships no virtualization fact. The probe reports
  ``none`` for both a bare host and a full VM (exactly the set the role treats as
  non-container) and the container type otherwise, so the command request is
  yielded only on a ``none`` answer. A barrier never raises, so an unavailable
  probe is treated as a non-container host and the update still runs.
* D3: the ``Restart systemd-networkd`` handler's ``async: 45 / poll: 0`` (Ansible
  fire-and-forget) runs synchronously: reemote has no async task, and a
  ``systemctl restart`` already waits for the job.
* D4: the ``(RE)Gather facts post setup`` handler is dropped entirely. reemote
  facts are read on demand by each barrier rather than cached for a whole play,
  and nothing after ``flush_handlers`` consumes the refreshed network facts, so
  the re-gather would be a no-op.
* D5: idempotence for every write is content-only (the install family and
  ``network_unit`` compare bytes), so a unit whose content matches but whose
  owner or mode drifted reports no change and queues no handler -- where
  Ansible's ``template``/``config_template`` would report both. No paired
  ``files.file`` metadata request is issued, matching the shipped ``systemd`` and
  ``nginx`` roles on the same trade-off.
* D6: the resolved configuration is written with
  :func:`~reemote.modules.files.install` at ``/etc/systemd/resolved.conf`` rather
  than ``network_unit``, because it lives outside ``/etc/systemd/network`` (which
  is all ``network_unit`` accepts) and has no reload chain of its own -- the
  ``Restart systemd-resolved`` handler owns its activation.
* D7: ``network_unit`` is always requested with ``reload=False``. The upstream
  role applies changes only through its (default-off) service-restart handler and
  never issues an implicit ``networkctl reload``, so disabling the operation's
  chained reload keeps the default-path behaviour faithful.
* D8: the per-family EL8 package list differs from EL9/EL10 upstream
  (``vars/redhat-8.yml`` ships only ``systemd-networkd``; 9/10 add ``dbus`` and
  ``systemd-udev``). The frozen ``REDHAT_PACKAGES`` uses the EL9/EL10 set, the
  role's declared EL platform; :attr:`SystemdNetworkdVars.packages` overrides it.
* the ``ansible_managed`` header the templates emit is frozen to the static
  string ``Ansible managed`` (reemote has no such variable), rendered as a plain
  ``# Ansible managed`` comment.
* the family guard is the body's opening ``if``, and an empty netdev/network/
  resolved set makes each of those steps a no-op: the role still creates the
  directory and installs the family packages, exactly as the unconditional
  upstream tasks do.
"""

import ipaddress
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..modules import systemd_networkd as networkd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint

# --- role constants (defaults/main.yml + vars/<OS>.yml, both target families) ---

#: The families the role runs on, mirroring the upstream ``meta/main.yml``
#: platforms (Debian, Ubuntu and EL). No Alpine branch exists (OpenRC is not
#: systemd), so an off-target host returns before its first ``yield``.
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")

#: ``vars/ubuntu.yml``, frozen to the Ubuntu target: the three packages,
#: ``_systemd_resolved_available: true`` and the initramfs command. The
#: ``systemd-resolved`` entry is listed because the family has it available.
UBUNTU_PACKAGES: tuple[str, ...] = ("dbus", "systemd-resolved", "udev")
UBUNTU_RESOLVED_AVAILABLE = True
UBUNTU_UPDATE_INITRAMFS = "/usr/sbin/update-initramfs -u"

#: ``vars/redhat-9.yml`` / ``vars/redhat-10.yml``: ``_systemd_resolved_available``
#: is false, so ``systemd-resolved`` is absent from the list, and the initramfs
#: command is ``dracut -f`` (D8 records the EL8 difference).
REDHAT_PACKAGES: tuple[str, ...] = ("dbus", "systemd-networkd", "systemd-udev")
REDHAT_RESOLVED_AVAILABLE = False
REDHAT_UPDATE_INITRAMFS = "dracut -f"

#: ``systemd_networkd_prefix``: the middle token of an auto-generated unit
#: filename (``<index>-<prefix>-<interface>``), used when an entry names none.
DEFAULT_PREFIX = "general"

#: ``/etc/systemd/network`` and the ``0755``/``0644`` modes the file tasks set.
NETWORK_DIR = "/etc/systemd/network"
RESOLVED_PATH = "/etc/systemd/resolved.conf"
DIR_MODE = "0755"
UNIT_MODE = "0644"

#: ``udev_units`` the ``Ensure required services are running`` handler starts,
#: enables and unmasks (masked: false) whenever networkd or udev was notified.
REQUIRED_SERVICE_UNITS: tuple[str, ...] = ("dbus", "systemd-udevd", "systemd-udev-trigger")

#: The EL systemd-udev-trigger drop-in the ``Clean-up systemd-udev override for
#: EL`` handler removes (RedHat only, gated on ``run_networkd``) -- the
#: https://bugzilla.redhat.com/2406525 workaround.
UDEV_TRIGGER_OVERRIDE = (
    "/usr/lib/systemd/system/systemd-udev-trigger.service.d/"
    "systemd-udev-trigger-no-reload.conf"
)

#: ``{{ ansible_managed }}``, frozen to the default string (reemote has no such
#: variable), rendered as the templates' leading ``# ...`` comment.
ANSIBLE_MANAGED = "# Ansible managed"

#: The stable ``op()`` names of the tasks that queue the networkd handler, so the
#: checkpoint can read the fan-in back out of its report.
PACKAGE_NAME = "Install systemd-networkd distro packages"
DIRECTORY_NAME = "Create systemd-networkd directory"
RESOLVED_NAME = "Create systemd-resolved config"
NETDEV_NAME = "Create systemd network device {filename}"
LINK_NAME = "Create systemd network link {filename}"
NETWORK_NAME = "Create systemd network {filename}"

#: ``systemd_networkd_epel_mirror``/``_centos_epel_key`` and the whole
#: ``systemd_networkd_repos`` install block are out of scope (D1); kept only as
#: documentation of what the RedHat EPEL branch used to configure.
CONTAINER_PROBE = "systemd-detect-virt --container"


# --- variables ---------------------------------------------------------------


def _as_tuple(value: Any) -> Any:
    """Coerce a scalar or a list to a tuple so the frozen model stays hashable.

    ``systemd_resolved``/``systemd_networkd_link`` are ``Key=Value`` hashes and
    the network ``dns``/``vlan`` keys may be spelled as a scalar or a list.
    Binding them as tuples keeps every field hashable, so the containing model
    can be ``frozen`` (design doc section 8.1).
    """
    if value is None:
        return ()
    if isinstance(value, (str, int, float, bool)):
        return (value,)
    if isinstance(value, dict):
        return tuple(value.items())
    if isinstance(value, (list, tuple)):
        return tuple(value)
    return (value,)


class NetworkSpec(BaseModel):
    """One entry of ``systemd_networks`` -- the fields a ``.network``/``.link``
    unit is rendered from.

    The tasks-read keys are declared; every other key (``config_overrides``,
    ``link_config_overrides``, ``static_routes``, ``routing_rules``,
    ``network_overrides_only``) is dropped by ``extra="ignore"`` because the
    branch that consumed it is out of scope (D1). ``address`` accepts a scalar
    or a list; a list is normalised into :attr:`addresses` (multiple ``Address``
    lines) by the before-validator.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    interface: str
    filename: str | None = None
    address: str | None = None
    addresses: tuple[str, ...] = ()
    netmask: str | int | None = None
    gateway: str | None = None
    bridge: str | None = None
    bond: str | None = None
    vlan: tuple[str, ...] = ()
    macvlan: str | None = None
    vxlan: str | None = None
    mtu: str | None = None
    usedns: bool | None = None
    ipforward: bool | None = None
    dns: tuple[str, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _normalise(cls, data: Any) -> Any:
        """Fold scalar/list spellings of ``address``/``vlan``/``dns`` to the model."""
        if not isinstance(data, dict):
            return data
        out = dict(data)
        address = out.get("address")
        if isinstance(address, (list, tuple)):
            out["addresses"] = tuple(
                item.get("address") if isinstance(item, dict) else item
                for item in address
            )
            out.pop("address")
        for key in ("vlan", "dns"):
            if key in out:
                out[key] = _as_tuple(out[key])
        if "mtu" in out and out["mtu"] is not None:
            out["mtu"] = str(out["mtu"])
        return out


class NetdevSpec(BaseModel):
    """One entry of ``systemd_netdevs`` -- arbitrary ``[Section]`` key/values.

    ``systemd-netdev.j2`` iterates the entry's own keys (skipping ``filename``)
    and emits each as a section, so the before-validator captures every
    non-``filename`` key as a ``(section, options)`` pair in the entry's order.
    Values are stringified exactly as the template's ``{{ value }}`` does (a
    Python ``True`` becomes ``True``, which systemd reads as a boolean).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    filename: str | None = None
    sections: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _from_sections(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        sections: list[tuple[str, tuple[tuple[str, str], ...]]] = []
        for key, value in data.items():
            if key == "filename":
                continue
            if isinstance(value, dict):
                rows = tuple((str(k), str(v)) for k, v in value.items())
            else:
                rows = ()
            sections.append((key, rows))
        return {"filename": data.get("filename"), "sections": tuple(sections)}


class SystemdNetworkdVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``systemd_networkd`` role mapping, so ``networks`` there
    sets :attr:`networks`. Sequences are ``tuple``, never ``list``. The four
    out-of-scope knobs (:attr:`interface_cleanup`,
    :attr:`disable_network_manager`, and the ``repos``/``package_repos_keys``
    EPEL pair) are carried so an existing inventory still binds, and do nothing
    (D1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``systemd_networkd_prefix``: the middle token of an auto-generated name.
    prefix: str = DEFAULT_PREFIX
    #: ``systemd_run_networkd``: whether the networkd/udev restart handlers
    #: actually fire (default off, exactly as upstream).
    run_networkd: bool = False
    #: ``systemd_interface_cleanup`` -- inert, the cleanup sweep is out of scope (D1).
    interface_cleanup: bool = False
    #: ``systemd_networkd_disable_network_manager`` -- inert (D1).
    disable_network_manager: bool = False
    #: ``systemd_netdevs``: the ``.netdev`` entries.
    netdevs: tuple[NetdevSpec, ...] = ()
    #: ``systemd_networks``: the ``.network``/``.link`` entries.
    networks: tuple[NetworkSpec, ...] = ()
    #: ``systemd_resolved``: the ``[Resolve]`` ``Key=Value`` pairs.
    resolved: tuple[tuple[str, str | int | bool], ...] = ()
    #: ``systemd_networkd_link``: the ``[Link]`` defaults every link carries.
    link: tuple[tuple[str, str | int | bool], ...] = (("MACAddressPolicy", "persistent"),)
    #: ``systemd_networkd_distro_packages``: ``None`` falls back to the family
    #: constant, as the role's ``_systemd_networkd_distro_packages`` does.
    packages: tuple[str, ...] | None = None
    #: ``systemd_resolved_available``: ``None`` falls back to the family constant.
    resolved_available: bool | None = None
    #: ``systemd_networkd_update_initramfs``: ``None`` falls back to the family.
    update_initramfs: str | None = None
    #: ``systemd_networkd_repos`` -- inert (D1).
    repos: tuple[dict[str, Any], ...] = ()
    #: ``systemd_networkd_package_repos_keys`` -- inert (D1).
    package_repos_keys: tuple[dict[str, Any], ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _normalise(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "resolved" in out:
            out["resolved"] = _as_tuple(out["resolved"])
        if "link" in out:
            out["link"] = _as_tuple(out["link"])
        if "packages" in out and out["packages"] is not None:
            out["packages"] = tuple(out["packages"])
        return out


# --- pure renderers (control-side, plain Python: no reemote[templates]) -------


def _render_unit(sections: list[tuple[str, tuple[tuple[str, str], ...]]], header: str) -> str:
    """Assemble ``[Section]`` blocks into one whole-file text.

    The inverse of :meth:`~reemote.modules.systemd_networkd.NetworkdConfig`'s
    parse shape and the direct analogue of the role's ``.j2`` output: a header
    comment, then each non-empty section as ``[Name]`` followed by its
    ``key=value`` rows, one blank line between sections, and exactly one trailing
    newline -- so the bytes are byte-stable across a preview and an apply.
    """
    rows = [f"{header}\n"] if header else []
    for name, options in sections:
        if not options:
            continue
        rows.append(f"[{name}]\n")
        rows.extend(f"{key}={value}\n" for key, value in options)
        rows.append("\n")
    return ("".join(rows).rstrip("\n") + "\n") if rows else ""


def _yesno(value: Any) -> str:
    """Ansible's ``| ternary('yes', 'no')`` for the networkd boolean knobs."""
    return "yes" if value else "no"


def _cidr(address: str, netmask: str | int | None) -> str:
    """Fold a bare address + optional netmask into the CIDR the role writes.

    Reproduces ``(... | ansible.utils.ipaddr('host'))``: an address that already
    carries a prefix is left alone, a dotted netmask becomes its prefix length
    (``255.255.255.0`` -> ``/24``), and an integer is used as the prefix directly.
    An address with no netmask is returned unqualified.
    """
    address = address.strip()
    if "/" in address or netmask in (None, ""):
        return address.rstrip("/")
    text = str(netmask).strip()
    if text.isdigit():
        return f"{address}/{text}"
    try:
        prefix = ipaddress.ip_network(f"0.0.0.0/{text}").prefixlen
    except ValueError:
        return f"{address}/{text}"
    return f"{address}/{prefix}"


def _network_addresses(spec: NetworkSpec) -> tuple[str, ...]:
    if spec.address is not None:
        return (spec.address,)
    return spec.addresses


def render_netdev(spec: NetdevSpec) -> str:
    """``templates/systemd-netdev.j2``: every declared section verbatim."""
    return _render_unit(list(spec.sections), ANSIBLE_MANAGED)


def render_link(spec: NetworkSpec, link_defaults: tuple[tuple[str, Any], ...]) -> str:
    """``templates/systemd-link.j2``: the match, MTU and the shared link defaults."""
    link_rows: list[tuple[str, str]] = []
    if spec.mtu:
        link_rows.append(("MTUBytes", str(spec.mtu)))
    link_rows.extend((str(key), str(value)) for key, value in link_defaults)
    sections = [
        ("Match", (("OriginalName", spec.interface),)),
        ("Link", tuple(link_rows)),
    ]
    return _render_unit(sections, ANSIBLE_MANAGED)


def render_network(spec: NetworkSpec) -> str:
    """``templates/systemd-network.j2``: the match, DHCP, addressing and link MTU."""
    addresses = _network_addresses(spec)
    scalar_dhcp = spec.address is not None and spec.address.lower() == "dhcp"
    network_rows: list[tuple[str, str]] = []
    for addr in addresses:
        if addr.lower() == "dhcp":
            network_rows.append(("DHCP", "yes"))
            continue
        network_rows.append(("Address", _cidr(addr, spec.netmask)))
        if spec.gateway:
            network_rows.append(("Gateway", spec.gateway))
    if spec.bridge:
        network_rows.append(("Bridge", spec.bridge))
    elif spec.bond:
        network_rows.append(("Bond", spec.bond))
    else:
        network_rows.extend(("VLAN", vlan) for vlan in spec.vlan)
        if spec.macvlan:
            network_rows.append(("MACVLAN", spec.macvlan))
        if spec.vxlan:
            network_rows.append(("VXLAN", spec.vxlan))
    if spec.ipforward is not None:
        network_rows.append(("IPForward", _yesno(spec.ipforward)))
    network_rows.extend(("DNS", server) for server in spec.dns)

    sections: list[tuple[str, tuple[tuple[str, str], ...]]] = [
        ("Match", (("Name", spec.interface),))
    ]
    if scalar_dhcp:
        sections.append(
            (
                "DHCP",
                (("UseDNS", _yesno(spec.usedns)), ("UseNTP", "yes"), ("RouteMetric", "20")),
            )
        )
    sections.append(("Network", tuple(network_rows)))
    link_rows: tuple[tuple[str, str], ...] = (("MTUBytes", str(spec.mtu)),) if spec.mtu else ()
    sections.append(("Link", link_rows))
    return _render_unit(sections, ANSIBLE_MANAGED)


def render_resolved(resolved: tuple[tuple[str, Any], ...]) -> str:
    """``templates/systemd-resolved.conf.j2``: the ``[Resolve]`` block (no header)."""
    rows = tuple((str(key), str(value)) for key, value in resolved)
    return _render_unit([("Resolve", rows)], "")


# --- filename resolution (vars/main.yml's ``_systemd_*_named``) ---------------


def _netdev_name(spec: NetdevSpec) -> str:
    for section, rows in spec.sections:
        if section.lower() == "netdev":
            for key, value in rows:
                if key.lower() == "name":
                    return value
    return ""


def named_netdevs(specs: tuple[NetdevSpec, ...], prefix: str) -> tuple[tuple[str, NetdevSpec], ...]:
    """Assign each netdev its filename: kept when set, else ``<i>-<prefix>-<Name>``.

    The index runs over the entries that name *no* filename, exactly as the
    role's ``rejectattr('filename', 'defined')`` loop assigns ``loop.index0``,
    and those auto-named entries follow the explicitly named ones.
    """
    named: list[tuple[str, NetdevSpec]] = []
    unnamed: list[tuple[str, NetdevSpec]] = []
    for spec in specs:
        if spec.filename:
            named.append((spec.filename, spec))
        else:
            unnamed.append((f"{len(unnamed)}-{prefix}-{_netdev_name(spec)}", spec))
    return tuple(named + unnamed)


def named_networks(specs: tuple[NetworkSpec, ...], prefix: str) -> tuple[tuple[str, NetworkSpec], ...]:
    """Assign each network its filename: kept when set, else ``<i>-<prefix>-<interface>``."""
    named: list[tuple[str, NetworkSpec]] = []
    unnamed: list[tuple[str, NetworkSpec]] = []
    for spec in specs:
        if spec.filename:
            named.append((spec.filename, spec))
        else:
            unnamed.append((f"{len(unnamed)}-{prefix}-{spec.interface}", spec))
    return tuple(named + unnamed)


# --- the resolved plan -------------------------------------------------------


@dataclass(frozen=True)
class SystemdNetworkdPlan:
    """One host's frozen writes and handler-notification name sets."""

    family: str
    run_networkd: bool
    packages: tuple[str, ...]
    resolved_name: str | None
    netdev_files: tuple[tuple[str, str, str], ...]  # (request name, unit filename, content)
    link_files: tuple[tuple[str, str, str], ...]
    network_files: tuple[tuple[str, str, str], ...]
    initramfs_command: str
    networkd_names: frozenset[str]
    udev_names: frozenset[str]
    initramfs_names: frozenset[str]
    resolved_names: frozenset[str]


def build_plan(hv: SystemdNetworkdVars, family: str) -> SystemdNetworkdPlan:
    """Freeze one host's writes from the resolved vars and the family constants."""
    if family == "RedHat":
        packages = hv.packages or REDHAT_PACKAGES
        resolved_available = REDHAT_RESOLVED_AVAILABLE if hv.resolved_available is None else hv.resolved_available
        initramfs_command = hv.update_initramfs or REDHAT_UPDATE_INITRAMFS
    else:
        packages = hv.packages or UBUNTU_PACKAGES
        resolved_available = UBUNTU_RESOLVED_AVAILABLE if hv.resolved_available is None else hv.resolved_available
        initramfs_command = hv.update_initramfs or UBUNTU_UPDATE_INITRAMFS

    write_resolved = bool(hv.resolved) and resolved_available
    resolved_name = RESOLVED_NAME if write_resolved else None

    netdev_files = tuple(
        (
            NETDEV_NAME.format(filename=f"{base}.netdev"),
            f"{base}.netdev",
            render_netdev(spec),
        )
        for base, spec in named_netdevs(hv.netdevs, hv.prefix)
    )
    network_named = named_networks(hv.networks, hv.prefix)
    link_files = tuple(
        (
            LINK_NAME.format(filename=f"{base}.link"),
            f"{base}.link",
            render_link(spec, hv.link),
        )
        for base, spec in network_named
    )
    network_files = tuple(
        (
            NETWORK_NAME.format(filename=f"{base}.network"),
            f"{base}.network",
            render_network(spec),
        )
        for base, spec in network_named
    )

    netdev_names = frozenset(name for name, _, _ in netdev_files)
    link_names = frozenset(name for name, _, _ in link_files)
    network_names = frozenset(name for name, _, _ in network_files)
    # Package/netdev/link/network writes queue the networkd handler; the resolved
    # write queues only the resolved handler, so it is not part of this set.
    networkd_names = frozenset({PACKAGE_NAME}) | netdev_names | link_names | network_names
    udev_names = link_names
    initramfs_names = link_names
    resolved_names = frozenset({RESOLVED_NAME}) if write_resolved else frozenset()

    return SystemdNetworkdPlan(
        family=family,
        run_networkd=hv.run_networkd,
        packages=packages,
        resolved_name=resolved_name,
        netdev_files=netdev_files,
        link_files=link_files,
        network_files=network_files,
        initramfs_command=initramfs_command,
        networkd_names=networkd_names,
        udev_names=udev_names,
        initramfs_names=initramfs_names,
        resolved_names=resolved_names,
    )


def resolved_content(hv: SystemdNetworkdVars) -> str:
    return render_resolved(hv.resolved)


# --- the deploys -------------------------------------------------------------


def install(v: SystemdNetworkdVars, family: str) -> Deploy:
    """``tasks/main.yml``'s package install, family-dispatched like ``apache``.

    Ubuntu takes the ``apt`` pair (an ``apt.update`` with the role's
    ``cache_valid_time`` then ``apt.packages``); RedHat takes a plain
    ``dnf.packages`` (``setup`` on that family refreshes no metadata). An empty
    package list yields nothing -- the role's ``when: ...packages | length > 0``
    gate.
    """
    packages = v.packages or (REDHAT_PACKAGES if family == "RedHat" else UBUNTU_PACKAGES)
    if not packages:

        def empty(host: Host) -> Generator[StageItem, Any]:
            return
            yield  # pragma: no cover - makes this an empty generator

        return empty

    if family == "RedHat":

        def deploy(host: Host) -> Generator[StageItem, Any]:
            yield op(
                dnf.packages,
                name=PACKAGE_NAME,
                packages=packages,
                sudo=True,
            )

        return deploy

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(apt.update, name="Update apt cache", cache_valid_time=600, sudo=True)
        yield op(
            apt.packages,
            name=PACKAGE_NAME,
            packages=packages,
            sudo=True,
        )

    return deploy


def configure(plan: SystemdNetworkdPlan, hv: SystemdNetworkdVars) -> Deploy:
    """``tasks/main.yml``'s default-path writes: directory, resolved, units.

    The directory (``file: state=directory mode=0755``) and every unit write are
    one wave; ``network_unit`` owns the ``.network``/``.netdev``/``.link`` files
    under ``/etc/systemd/network`` and the resolved file is a ``files.install``
    to ``/etc/systemd/resolved.conf`` (D6). No write chains a reload (D7).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield from install(hv, plan.family)(host)
        yield op(
            files.directory,
            name=DIRECTORY_NAME,
            path=NETWORK_DIR,
            mode=DIR_MODE,
            sudo=True,
        )
        if plan.resolved_name is not None:
            yield op(
                files.install,
                name=RESOLVED_NAME,
                content=resolved_content(hv),
                dest=RESOLVED_PATH,
                mode=UNIT_MODE,
                user="root",
                group="root",
                sudo=True,
            )
        for name, filename, content in plan.netdev_files:
            yield op(
                networkd.network_unit,
                name=name,
                filename=filename,
                content=content,
                reload=False,
                sudo=True,
            )
        for name, filename, content in plan.link_files:
            yield op(
                networkd.network_unit,
                name=name,
                filename=filename,
                content=content,
                reload=False,
                sudo=True,
            )
        for name, filename, content in plan.network_files:
            yield op(
                networkd.network_unit,
                name=name,
                filename=filename,
                content=content,
                reload=False,
                sudo=True,
            )

    return deploy


def ensure_services(notified: frozenset[str]) -> Deploy:
    """The ``Ensure required services are running`` handler.

    One ``systemd.service`` (started + enabled) and one ``systemd.mask``
    (unmask) per required unit, on the notified hosts only. ``masked: false`` has
    no ``systemd.service`` argument, so it is the separate ``mask`` operation.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.name not in notified:
            return
        for unit in REQUIRED_SERVICE_UNITS:
            yield op(
                systemd.service,
                name=f"Ensure {unit} is running (handler)",
                service=unit,
                running=True,
                enabled=True,
                sudo=True,
            )
            yield op(
                systemd.mask,
                name=f"Ensure {unit} is unmasked (handler)",
                unit=unit,
                masked=False,
                sudo=True,
            )

    return deploy


def restart_networkd(notified: frozenset[str]) -> Deploy:
    """The ``Restart systemd-networkd`` handler (gated on ``run_networkd``)."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.name not in notified:
            return
        yield op(
            systemd.service,
            name="Restart systemd-networkd (handler)",
            service="systemd-networkd",
            running=True,
            restarted=True,
            enabled=True,
            sudo=True,
        )

    return deploy


def restart_udev(notified: frozenset[str], family: str) -> Deploy:
    """The ``Restart systemd-udev`` handler and its EL override cleanup.

    Both the RedHat ``Clean-up systemd-udev override for EL`` file removal and
    the ``systemd-udev-trigger`` restart sit behind the same
    ``systemd_run_networkd`` gate upstream, so they share this deploy.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.name not in notified:
            return
        if family == "RedHat":
            yield op(
                files.file,
                name="Clean-up systemd-udev override for EL (handler)",
                path=UDEV_TRIGGER_OVERRIDE,
                present=False,
                sudo=True,
            )
        yield op(
            systemd.service,
            name="Restart systemd-udev (handler)",
            service="systemd-udev-trigger",
            running=True,
            restarted=True,
            sudo=True,
        )

    return deploy


def restart_resolved(notified: frozenset[str]) -> Deploy:
    """The ``Restart systemd-resolved`` handler (never gated)."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.name not in notified:
            return
        yield op(
            systemd.service,
            name="Restart systemd-resolved (handler)",
            service="systemd-resolved",
            running=True,
            restarted=True,
            enabled=True,
            sudo=True,
        )

    return deploy


def update_initramfs(notified: frozenset[str], command: str) -> Deploy:
    """The ``Update initramfs`` handler, container-gated through an ``act`` read.

    The command is only relevant when the role actually configured the network,
    so it runs on a real host only; a dry run reports the plan and stops before
    this wave.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.name not in notified:
            return
        probe = yield act(
            Shell,
            command=CONTAINER_PROBE,
            name="Detect a container for update-initramfs",
        )
        if probe["stdout"].strip() not in ("", "none"):
            return
        yield act(Shell, command=command, name="Update initramfs (handler)", sudo=True)

    return deploy


# --- the role ----------------------------------------------------------------


def systemd_networkd(v: VarsSet[SystemdNetworkdVars]) -> Deploy:
    """Write systemd-networkd units and run the role's handlers on Ubuntu/RedHat.

    Args:
        v: The role's resolved variables, one :class:`SystemdNetworkdVars` per
            host (``resolve_vars(SystemdNetworkdVars, "systemd_networkd",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. Returns ``None`` for every host
        -- including one outside the target families -- because no composing role
        consumes outputs from this one.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return
        family = host.family
        plan = build_plan(hv, family)

        yield from configure(plan, hv)(host)
        report = yield checkpoint("configure done")

        networkd_notified = changed_hosts(report, plan.networkd_names)
        udev_notified = changed_hosts(report, plan.udev_names)
        initramfs_notified = changed_hosts(report, plan.initramfs_names)
        resolved_notified = changed_hosts(report, plan.resolved_names)

        # handlers/main.yml order: services-running (listens networkd + udev),
        # the run_networkd-gated restarts, resolved, then initramfs.
        if plan.packages:
            yield from ensure_services(networkd_notified | udev_notified)(host)
        if plan.run_networkd:
            yield from restart_networkd(networkd_notified)(host)
            yield from restart_udev(udev_notified, family)(host)
        yield from restart_resolved(resolved_notified)(host)
        yield from update_initramfs(initramfs_notified, plan.initramfs_command)(host)

    return deploy


__all__ = [
    "NetdevSpec",
    "NetworkSpec",
    "SystemdNetworkdVars",
    "systemd_networkd",
]
