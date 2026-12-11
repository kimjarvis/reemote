# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The WireGuard role (migrated from ``githubixx/ansible-role-wireguard``).
#
# Installs and configures a wg-quick WireGuard interface on Ubuntu and RedHat
# hosts: the apt/dnf package work and the optional ``wireguard`` kernel module,
# the interface keypair, the ``/etc/wireguard/<interface>.conf`` file rendered
# from typed peer variables, the ``wg-quick@<interface>`` unit state, and the
# role's single ``reconfigure wireguard`` handler. :func:`wireguard` is the
# whole task list, and :class:`WireguardVars` is ``defaults/main.yml``, bound
# from the inventory entry's ``wireguard`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`. The heavy lifting lives in the
# existing :mod:`reemote.modules.wireguard` operations -- ``ensure_keypair``
# and ``configure_interface`` own the key-preserving, secret-free config
# install, ``sync_peers`` is the handler's syncconf arm, and
# ``manage_service`` the unit reconciliation.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families. The role's
# Debian-vanilla and EL8 (``kmod-wireguard``/COPR) branches are out of scope,
# so its ``include_tasks`` OS dispatch collapses to the two frozen package
# tables below, selected by the body's ``host.family`` switch; the opt-in
# netplan variant is out of scope too.
#
# The stream carries four waves:
#
# 0. :func:`install` -- the family's packages and, unless
#    :attr:`WireguardVars.install_kernel_module` is false, the ``modprobe
#    wireguard`` request -- closed by the ``wg --help`` probe barrier.
# 1. :func:`keys` -- the ``/etc/wireguard`` directory at ``0700`` and
#    ``wireguard.ensure_keypair`` -- closed by the ``WireguardPublicKey`` fact
#    barrier, which only reads a key once the generation request applied.
# 2. :func:`configure` -- ``wireguard.configure_interface`` (the one
#    notifying request), the legacy ``.reload-module-on-update`` removal and
#    ``wireguard.manage_service`` -- closed by ``checkpoint("configure done")``.
# 3. :func:`handler` -- the syncconf arm (``wireguard.sync_peers``) or the
#    restart arm (``wireguard.manage_service(restarted=True)``), only on the
#    hosts the checkpoint selected.
#
# The two reads the play took *between* tasks -- the ``wg --help`` syncconf
# probe and the ``stat``/``slurp``/``register`` key dance -- are a barrier and
# module facts respectively, so nothing is frozen in a control-side plan dict:
# the per-host body *is* the plan. :func:`wireguard` returns
# :class:`WireguardOutputs` on every path, including the family guard's early
# return, because a composing role captures it with
# ``out = yield from scoped("wireguard", wireguard(v))(host)``.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1 -- the host-family guard is the body's opening ``if``: a host outside
#   the target families returns before it yields anything, so it emits no
#   requests, no barriers and no log lines at all.
# * D2 -- peers come from :attr:`WireguardVars.peers`, typed inventory data.
#   The role derived every ``[Peer]`` block from ``hostvars`` over
#   ``ansible_play_hosts`` -- each peer's on-host ``wg pubkey`` shared across
#   the play, plus the ``wireguard_dc`` hub, ``wireguard_as_spoke`` and
#   per-peer ``endpoint``/``allowed_ips`` shaping. reemote has no cross-host
#   channel inside one deploy, and faking one would couple hosts that must
#   stay independently rerunnable. The role instead publishes each host's own
#   :class:`WireguardOutputs.public_key` for a composing program to collect.
#   Preshared keys are not supported either way: ``wg show dump`` redacts
#   them, so the module refuses to manage what it cannot verify.
# * D3 -- the private key is generated once on the target and preserved there
#   (``<key_dir>/<interface>.key``). ``wireguard_private_key`` is not a
#   variable, and nothing slurps key material back to the controller:
#   plans and logs never carry a secret, which was the Ansible role's own
#   ``no_log`` wish elevated to a structural guarantee.
# * D4 -- the optional Interface keys the template rendered -- ``DNS``,
#   ``FwMark``, ``Table``, ``PreUp``/``PostUp``/``PreDown``/``PostDown`` and
#   ``SaveConfig`` -- have no :func:`~reemote.modules.wireguard.configure_interface`
#   parameters yet, so the role ships without the matching variables.
#   Tracked by https://github.com/kimjarvis/reemote/issues/136.
# * D5 -- ``modprobe`` runs once, not with Ansible's ``retries: 10``/
#   ``delay: 10`` loop; a failure is the deploy's error, the same outcome the
#   role's ten exhausted retries produced.
# * D6 -- inert or dropped variables: ``wireguard_remote_directory`` (the
#   ``key_dir`` field covers its non-netplan value), ``wireguard_conf_owner``
#   / ``_group`` / ``_mode`` (the module enforces ``root:root 0600``),
#   ``wireguard_conf_backup``, ``wireguard_flush_handlers`` (the in-stream
#   checkpoint always runs the handler at end of stage), the deprecated
#   ``wireguard_ubuntu_update_cache`` alias, ``wireguard_ubuntu_use_netplan``
#   and ``wireguard_rockylinux8_installation_method``.
# * D7 -- the handler arms are narrower than the role's bash. The syncconf
#   arm's ``systemctl is-active ... || systemctl start ...`` preamble forced
#   an interface up even when ``wireguard_service_state: stopped`` was asked
#   for; here a stopped interface stays stopped (``sync_peers`` no-ops while
#   the interface is inactive, and the restart arm sends nothing at all).
# * D8 -- the template's quirks that are *kept*: ``ListenPort`` is emitted
#   only when this host's ``endpoint`` is set (the role's
#   ``wireguard_endpoint is defined and != ""`` gate), a peer with no
#   ``allowed_ips`` falls back to its ``address`` as a ``/32``/``/128`` host
#   route, and an empty peer endpoint means "no endpoint", never a hostname
#   fallback.
# """

import ipaddress
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts
from ..hosts import Host
from ..modules import apt, dnf, files, server
from ..modules import wireguard as wg
from ..modules.wireguard import WireguardPeerConfig, WireguardPublicKey
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, fact

# --- role constants (defaults/main.yml + the setup-<OS>.yml tables) -----------

#: ``wireguard_ubuntu_cache_valid_time: "3600"``, frozen to the Ubuntu path.
#: The RedHat setup tasks only pass ``cache_only``-free ``dnf`` metadata
#: refreshes, which ``dnf.packages(update_cache=...)`` owns.
CACHE_VALID_TIME = 3600

#: ``wireguard_remote_directory`` for the wg-quick (non-netplan) path, the
#: module's own default. Darwin and netplan layouts are out of scope (D6).
KEY_DIR = "/etc/wireguard"

#: ``wireguard_interface: "wg0"``.
DEFAULT_INTERFACE = "wg0"

#: ``wireguard_port: "51820"``, the only value the role documents as default.
DEFAULT_PORT = 51820

#: The dkms-era marker file ``tasks/main.yml`` removes unconditionally.
RELOAD_MARKER = ".reload-module-on-update"

#: ``community.general.modprobe name=wireguard``, gated by
#: ``wireguard_install_kernel_module``.
KERNEL_MODULE = "wireguard"

#: ``tasks/setup-ubuntu.yml``'s pair: the ``wireguard`` meta-package in, the
#: obsolete ``wireguard-dkms`` out (the in-kernel module replaced it).
UBUNTU_PACKAGES = ("wireguard",)
UBUNTU_LEGACY_PACKAGES = ("wireguard-dkms",)

#: ``tasks/setup-fedora.yml``/``setup-rocky.yml``/``setup-almalinux.yml``.
REDHAT_PACKAGES = ("wireguard-tools",)

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")


# --- variables ---------------------------------------------------------------


class Peer(BaseModel):
    """One desired ``[Peer]`` block: an item of ``wireguard_peers`` (D2).

    The fields mirror what the role's template could render per peer; the
    loop over ``ansible_play_hosts`` is replaced by the operator listing the
    peers in the inventory. ``extra="allow"`` keeps any further key a future
    template learns to read, and the model is frozen so the containing
    :class:`WireguardVars` stays hashable.
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    public_key: str
    #: An empty endpoint is "no endpoint" -- never a hostname fallback (D8).
    endpoint: str | None = None
    allowed_ips: tuple[str, ...] = ()
    #: Only consulted to build the default ``allowed_ips`` host route (D8);
    #: it is not rendered into the peer block.
    address: str | None = None
    persistent_keepalive: int | None = None

    @field_validator("public_key")
    @classmethod
    def _public_key_required(cls, value: str) -> str:
        """Every ``[Peer]`` the role rendered started from a derived key."""
        if not value:
            raise ValueError("a peer needs a public_key")
        return value


class WireguardVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``wireguard`` role mapping, so ``addresses`` there sets
    :attr:`addresses`. Sequences are ``tuple``, never ``list``: the model is
    frozen and hashable, and a value that reaches :func:`~reemote.core.op`
    must hash (design doc section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``wireguard_interface``. Also the ``wg-quick@<interface>`` unit name.
    interface: str = DEFAULT_INTERFACE
    #: ``wireguard_address`` (the role's deprecated single-address spelling),
    #: merged ahead of :attr:`addresses`; at least one of the two must carry
    #: a value, the role's own "one of them is required" gate.
    address: str | None = None
    #: ``wireguard_addresses`` -- the interface's own VPN addresses with
    #: their CIDR prefixes.
    addresses: tuple[str, ...] = ()
    #: ``wireguard_port``. Rendered as ``ListenPort`` only when
    #: :attr:`endpoint` is set (D8).
    port: int = DEFAULT_PORT
    #: This host's own advertised endpoint (the role's per-host
    #: ``wireguard_endpoint``). Its presence is the template's ``ListenPort``
    #: gate; ``""`` counts as unset, the role's own contract.
    endpoint: str | None = None
    #: ``wireguard_mtu``, an optional ``MTU`` line.
    mtu: int | None = None
    #: ``wireguard_remote_directory`` for the wg-quick path (D6).
    key_dir: str = KEY_DIR
    #: ``wireguard_peers`` does not exist in the role -- this is the D2
    #: replacement for the whole ``hostvars`` mesh loop.
    peers: tuple[Peer, ...] = ()
    #: ``wireguard_update_cache`` (and its deprecated Ubuntu alias): refresh
    #: metadata before installing, via ``apt.update`` on Ubuntu and
    #: ``dnf.packages(update_cache=...)`` on RedHat.
    update_cache: bool = True
    #: ``wireguard_install_kernel_module``: run ``modprobe wireguard``.
    install_kernel_module: bool = True
    #: ``wireguard_service_state``: what the final service task asks for.
    service_state: Literal["started", "stopped", "restarted"] = "started"
    #: ``wireguard_service_enabled`` ("yes"/"no" strings coerce to bool).
    service_enabled: bool = True
    #: ``wireguard_interface_restart``: force the handler's restart arm even
    #: when ``wg syncconf`` is available.
    interface_restart: bool = False
    #: ``null`` falls back to the family's package table
    #: (:data:`UBUNTU_PACKAGES` or :data:`REDHAT_PACKAGES`); the house
    #: multi-family override for a family that names the tools package
    #: differently (the Ubuntu ``wireguard`` meta-package, say, is a
    #: ``wireguard-tools`` dependency an operator may want to pin instead).
    packages: tuple[str, ...] | None = None


@dataclass(frozen=True)
class WireguardOutputs:
    """What :func:`wireguard` publishes to a composing role.

    ``interface`` is the managed interface name, and ``public_key`` this
    host's WireGuard public key -- the value the Ansible role shared through
    ``hostvars`` so every other host could render its ``[Peer]`` block (D2).
    A composing program collects these outputs across the inventory to build
    each host's :attr:`WireguardVars.peers` tuple. Empty on a host the role
    skipped.
    """

    interface: str
    public_key: str = ""


@dataclass(frozen=True)
class WireguardPlan:
    """One host's resolved configure targets, built by :func:`configure_plan`.

    Everything the configure and handler stages need is decided *before* the
    first request of their wave is built -- the merged addresses, the gated
    listen port, the peer tuples converted to the module's
    :class:`~reemote.modules.wireguard.WireguardPeerConfig` -- so both stages
    are a pure function of this one frozen object.
    """

    interface: str
    addresses: tuple[str, ...]
    listen_port: int | None
    mtu: int | None
    peers: tuple[WireguardPeerConfig, ...]
    key_dir: str
    marker_path: str
    enabled: bool
    running: bool
    restarted: bool
    #: Whether the handler takes its restart arm regardless of the probe.
    interface_restart: bool
    #: The family branch the plan was built for; labels the reports.
    family: str


# --- pure helpers ------------------------------------------------------------


def has_syncconf(stdout: str) -> bool:
    """The role's ``'syncconf:' in stdout`` availability probe.

    ``tasks/main.yml`` ran ``wg --help`` and set ``syncconf_avail`` from
    whether the usage text mentions the subcommand; the handler's two arms
    branch on that one boolean.
    """
    return "syncconf:" in stdout


def effective_addresses(address: str | None, addresses: tuple[str, ...]) -> tuple[str, ...]:
    """The role's ``wireguard_address``/``wireguard_addresses`` merge.

    One of the two is required -- the README's own gate -- and the deprecated
    singular spelling comes first, matching the template's Address line order.

    Raises:
        ValueError: Neither variable carries an address, so the interface
            would come up unaddressed. Raised before the first request is
            built, so nothing is half-applied.
    """
    merged = tuple(value for value in (address, *addresses) if value)
    if not merged:
        raise ValueError(
            "at least one WireGuard address is required "
            "(set `address` or `addresses`)"
        )
    return merged


def listen_port_for(port: int, endpoint: str | None) -> int | None:
    """The template's ``ListenPort`` gate: only hosts with an endpoint listen.

    ``wg.conf.j2`` emitted ``ListenPort`` inside
    ``{% if wireguard_endpoint is defined and wireguard_endpoint != "" %}``;
    the empty-string-is-no-endpoint contract the README documents applies to
    the gate too (D8).
    """
    return port if endpoint else None


def peer_configs(peers: tuple[Peer, ...]) -> tuple[WireguardPeerConfig, ...]:
    """Convert the typed peer models to the module's hashable dataclasses.

    A peer with no ``allowed_ips`` falls back to its own ``address`` as a
    host route -- ``/32`` for IPv4, ``/128`` for IPv6, exactly the template's
    ``ansible.utils.ipv4``-filter logic done with the stdlib. An empty
    endpoint string normalizes to "no endpoint" rather than a blank line.

    Raises:
        ValueError: A peer has neither ``allowed_ips`` nor ``address``, or
            its address is not a valid CIDR/prefix, so no host route exists
            to fall back to. Raised before the configure wave is built.
    """
    configs: list[WireguardPeerConfig] = []
    for peer in peers:
        allowed_ips = tuple(peer.allowed_ips)
        if not allowed_ips:
            if not peer.address:
                raise ValueError(
                    f"peer {peer.public_key!r} needs allowed_ips, or an "
                    "address to derive the host route from"
                )
            try:
                prefix = ipaddress.ip_interface(peer.address)
            except ValueError as exc:
                raise ValueError(
                    f"peer {peer.public_key!r} has an invalid address "
                    f"{peer.address!r}: {exc}"
                ) from exc
            host_route = f"{prefix.ip}/{prefix.max_prefixlen}"
            allowed_ips = (host_route,)
        configs.append(
            WireguardPeerConfig(
                public_key=peer.public_key,
                allowed_ips=allowed_ips,
                endpoint=peer.endpoint or None,
                persistent_keepalive=peer.persistent_keepalive,
            )
        )
    return tuple(configs)


def config_request_name(interface: str) -> str:
    """The one notifying request's stable name (the notification channel)."""
    return f"Create WireGuard configuration file ({interface})"


def configure_plan(hv: WireguardVars, family: str) -> WireguardPlan:
    """Freeze every read the configure and handler stages need.

    Control-side work performed inside the body: the address merge, the
    ``ListenPort`` gate, the peer conversion and the ``service_state``
    partition all resolve here, once, before any request is built.
    """
    return WireguardPlan(
        interface=hv.interface,
        addresses=effective_addresses(hv.address, hv.addresses),
        listen_port=listen_port_for(hv.port, hv.endpoint),
        mtu=hv.mtu,
        peers=peer_configs(hv.peers),
        key_dir=hv.key_dir,
        marker_path=f"{hv.key_dir.rstrip('/')}/{RELOAD_MARKER}",
        enabled=hv.service_enabled,
        running=hv.service_state != "stopped",
        restarted=hv.service_state == "restarted",
        interface_restart=hv.interface_restart,
        family=family,
    )


def notifying_names(plan: WireguardPlan) -> tuple[str, ...]:
    """Every request name that queues the ``reconfigure wireguard`` handler.

    In the role only the ``template`` task carried ``notify:``; the legacy
    marker removal and the final service task never notified, so their names
    are deliberately absent.
    """
    return (config_request_name(plan.interface),)


# --- helper deploys ----------------------------------------------------------


def install(v: WireguardVars, family: str = "Ubuntu") -> Deploy:
    """``tasks/setup-<OS>.yml`` plus the ``modprobe`` task.

    Branch-free with respect to facts: the package names and the update/cache
    knobs come from the resolved variables and the family table. The Ubuntu
    cache refresh is ``apt.update(cache_valid_time=3600)`` -- idempotent
    within the window via the ``AptUpdateStamp`` fact (Ansible's
    ``cache_valid_time``); the ``wireguard-dkms`` removal maps the role's
    ``state: absent`` task, and ``files``/apt idempotence makes it a no-op
    once gone. ``modprobe wireguard`` is the ``install_kernel_module`` gate
    (D5: one attempt, not ten). None of these notify.
    """
    if family == "RedHat":
        packages = v.packages or REDHAT_PACKAGES

        def deploy(host: Host) -> Generator[StageItem, Any]:
            yield op(
                dnf.packages,
                name="Ensure WireGuard is installed on RHEL",
                packages=packages,
                update_cache=v.update_cache,
                sudo=True,
            )
            if v.install_kernel_module:
                yield op(
                    server.modprobe,
                    name=f"Add {KERNEL_MODULE} module",
                    module=KERNEL_MODULE,
                    sudo=True,
                )

        return deploy

    packages = v.packages or UBUNTU_PACKAGES

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if v.update_cache:
            yield op(
                apt.update,
                name="Update apt cache",
                cache_valid_time=CACHE_VALID_TIME,
                sudo=True,
            )
        yield op(
            apt.packages,
            name="Ensure WireGuard is installed on Debian",
            packages=packages,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove the obsolete WireGuard DKMS package",
            packages=UBUNTU_LEGACY_PACKAGES,
            present=False,
            sudo=True,
        )
        if v.install_kernel_module:
            yield op(
                server.modprobe,
                name=f"Add {KERNEL_MODULE} module",
                module=KERNEL_MODULE,
                sudo=True,
            )

    return deploy


def keys(v: WireguardVars) -> Deploy:
    """The ``file state=directory`` task plus the keypair lifecycle.

    The directory request maps the role's ``/etc/wireguard`` ``mode 0700``
    task; ``ensure_keypair`` replaces the ``stat``/``wg genkey``/``slurp``
    dance wholesale -- it generates only when the key file is absent,
    validates and tightens an existing one, and refuses to rotate a key whose
    interface is already live (D3). ``WireguardKeypairCommand`` creates the
    directory itself, but the explicit request keeps the mode convergent when
    the directory pre-exists world-readable.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.directory,
            name="Ensure the WireGuard configuration directory",
            path=v.key_dir,
            user="root",
            group="root",
            mode="0700",
            sudo=True,
        )
        yield op(
            wg.ensure_keypair,
            name="Ensure the WireGuard keypair",
            interface=v.interface,
            key_dir=v.key_dir,
            sudo=True,
        )

    return deploy


def configure(plan: WireguardPlan) -> Deploy:
    """The ``template``, marker-``file`` and final ``service`` tasks.

    ``configure_interface`` is the template task: the config is rendered
    control-side as a secret-free template, compared against the masked
    on-target file, and installed by the spool-and-insert path -- the whole
    request carries no private key, and plans and logs never do (D3). Its
    stable ``name=`` is the notification channel. The marker removal and the
    service reconciliation complete the wave; neither notifies.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            wg.configure_interface,
            name=config_request_name(plan.interface),
            interface=plan.interface,
            address=plan.addresses,
            listen_port=plan.listen_port,
            mtu=plan.mtu,
            peers=plan.peers,
            key_dir=plan.key_dir,
            sudo=True,
        )
        yield op(
            files.file,
            name="Ensure legacy reload-module-on-update is absent",
            path=plan.marker_path,
            present=False,
            sudo=True,
        )
        yield op(
            wg.manage_service,
            name=f"Ensure wg-quick@{plan.interface} has selected state and enabled on boot",
            interface=plan.interface,
            enabled=plan.enabled,
            running=plan.running,
            restarted=plan.restarted,
            sudo=True,
        )

    return deploy


def handler(plan: WireguardPlan, notified: frozenset[str], restart: bool) -> Deploy:
    """``handlers/main.yml``'s ``reconfigure wireguard``, per host.

    ``restart`` is the body's ``wireguard__restart_interface`` fact: the
    role's own ``wireguard_interface_restart`` flag or a probe that found no
    ``wg syncconf``. The restart arm maps the stop/start loop through
    ``manage_service(restarted=True)``; the syncconf arm *is*
    :func:`~reemote.modules.wireguard.sync_peers` -- ``wg-quick strip`` plus
    ``wg syncconf``, spooled beside the configuration. An empty ``notified``
    set yields no request, the converged no-op Ansible's handler gives for
    free, and a host the role was asked to leave stopped stays stopped (D7).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.name not in notified or not plan.running:
            return
        if restart:
            yield op(
                wg.manage_service,
                name=f"Restart wg-quick@{plan.interface} (handler)",
                interface=plan.interface,
                enabled=plan.enabled,
                running=True,
                restarted=True,
                sudo=True,
            )
        else:
            yield op(
                wg.sync_peers,
                name=f"Sync wg-quick@{plan.interface} peers (handler)",
                interface=plan.interface,
                key_dir=plan.key_dir,
                sudo=True,
            )

    return deploy


# --- the role ----------------------------------------------------------------


def wireguard(v: VarsSet[WireguardVars]) -> Deploy:
    """Install and configure a wg-quick interface on Ubuntu and RedHat hosts.

    Args:
        v: The role's resolved variables, one :class:`WireguardVars` per host
            (``resolve_vars(WireguardVars, "wireguard", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns
        :class:`WireguardOutputs` for every host it runs -- including a host
        outside the target families, whose outputs carry an empty key.

    Raises:
        ValueError: No address is configured for the interface, a peer has no
            way to derive its host route, or the ``wg --help`` probe exited
            non-zero (the tools are missing even after the install wave). The
            first two raise before any request is built; the probe raises
            after the install wave applied, mirroring the role's failed task.
    """

    def deploy(host: Host) -> Generator[StageItem, Any, WireguardOutputs]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            # The outputs still have to be published: a composing role
            # captures this return value with `yield from` (§18.2).
            return WireguardOutputs(interface=hv.interface)
        family = host.family

        # The role's "one of wireguard_address/wireguard_addresses is
        # required" gate and the peer route fallback, resolved before
        # anything is built or sent: a bad variable raises here, not
        # mid-wave. The probe answer is the only read the plan defers.
        plan = configure_plan(hv, family)

        # Wave 0: the packages and the module. The probe barrier below closes
        # the wave, which is what makes the tools installed before it runs.
        yield from install(hv, family)(host)

        # ``wg --help`` then ``syncconf_avail`` -- an act barrier, because
        # reemote has no command operation and the result is data: the
        # handler arm chosen at the end of the body depends on it.
        probe = yield act(Shell, command="wg --help", name="wg --help")
        if probe["exit_status"] != 0:
            raise ValueError(
                f"{host.name}: wg --help probe failed "
                f"(exit {probe['exit_status']}): {probe['stderr'].strip()}"
            )
        syncconf = has_syncconf(probe["stdout"])

        # Wave 1: directory + keypair. The public-key fact barrier closes it
        # and reads the key only once a generated one exists; the secret
        # itself never travels to the controller (D3).
        yield from keys(hv)(host)
        public_key = yield fact(
            WireguardPublicKey,
            hv.interface,
            hv.key_dir,
            name="read WireGuard public key",
            sudo=True,
        )

        # Wave 2: configure, then read its own outcome. The checkpoint must
        # immediately follow the stage it reports on; one placed after the
        # handler wave would read the handler's entries and notify nobody.
        yield from configure(plan)(host)
        wave_report = yield checkpoint("configure done")

        notified = changed_hosts(wave_report, notifying_names(plan))

        # Wave 3: the handler, only on the hosts the checkpoint selected.
        # The role's restart-fallback fact, recomputed for this host.
        yield from handler(plan, notified, restart=plan.interface_restart or not syncconf)(host)

        return WireguardOutputs(interface=plan.interface, public_key=public_key or "")

    return deploy


__all__ = [
    "WireguardOutputs",
    "WireguardVars",
    "wireguard",
]
