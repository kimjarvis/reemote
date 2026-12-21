# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``wireguard`` role.

Like the ``apache`` precedent, the role is imported library code
(``from reemote.roles import wireguard``) and replayed against
``SimulatedHost`` through the real wave driver, so every claim -- the
family guard, the probe barrier, the keypair wave, the checkpoint-driven
handler, the convergence of a rerun -- is proven through ``run_waves``.

The two migration claims pinned here:

* **convergence** -- a second pass over the same persistent hosts changes
  nothing on Ubuntu. The RedHat pass keeps exactly one always-changed
  entry: ``dnf.packages(update_cache=True)`` is stateless, the same answer
  Ansible's ``dnf`` module gives, so it is asserted rather than hidden.
* **handler gating** -- the ``Sync wg-quick@<iface> peers (handler)`` (or
  restart) line exists only on the pass whose ``checkpoint("configure
  done")`` found the one notifying request changed; a converged pass has
  no handler record at all, and a host asked to stay stopped never gets
  one (deviation D7).

Seeding notes:

* the ``wg --help`` probe rides the first-class action seam: the canned
  record lives in ``host.shell_results["wg --help"]`` and the syncconf
  arm/restart arm tests are two different stdout strings.
* the simulation's keypair mutator writes a valid base64 private key and
  a deterministic public key, and ``manage_wireguard_service("start")``
  syncs the peer table from the installed config -- which is why the
  first pass's syncconf handler arm is a faithful no-op, not a cheat.
* no between-pass bridge exists: every store the role touches (apt/dnf
  packages, ``kernel_modules``, ``remote_files``/``file_stats``/
  ``directory_stats``, the wireguard interface/peer/service seams) is
  maintained by the simulation's own mutators.
"""

import hashlib
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import WireguardOutputs, WireguardVars, wireguard
from reemote.roles.wireguard import (
    REDHAT_PACKAGES,
    UBUNTU_PACKAGES,
    Peer,
    configure_plan,
    effective_addresses,
    has_syncconf,
    listen_port_for,
    notifying_names,
    peer_configs,
)
from reemote.rolevars import resolve_vars
from reemote.stages import scoped
from tests.simulated_host import SimulatedHost

PROBE = "wg --help"
WG_HELP_SYNCCONF = (
    "Usage: wg <command> [...]\n"
    "\n"
    "Commands:\n"
    "  addconf:     Add or update peers via stdin\n"
    "  syncconf:    Synchronize peers via stdin, removing unknown ones\n"
    "  show:        Show the current WireGuard network configuration\n"
)
WG_HELP_NO_SYNCCONF = (
    "Usage: wg <command> [...]\n"
    "\n"
    "Commands:\n"
    "  addconf:     Add or update peers via stdin\n"
    "  show:        Show the current WireGuard network configuration\n"
)

KEY_DIR = "/etc/wireguard"
WG0_KEY = f"{KEY_DIR}/wg0.key"
WG0_CONF = f"{KEY_DIR}/wg0.conf"
MARKER = f"{KEY_DIR}/.reload-module-on-update"
UNIT = "wg-quick@wg0.service"

PEER_A = "A" * 43 + "="
PEER_B = "B" * 43 + "="
SEEDED_PRIVATE = "C" * 43 + "="

#: The stable request names are the role's notification channel, so the
#: test spells them out the way an operator sees them in ``report.tree()``.
INSTALL_UBUNTU_NAMES = (
    "Update apt cache",
    "Ensure WireGuard is installed on Debian",
    "Remove the obsolete WireGuard DKMS package",
    "Add wireguard module",
)
INSTALL_RHEL_NAMES = (
    "Ensure WireGuard is installed on RHEL",
    "Add wireguard module",
)
KEYS_NAMES = (
    "Ensure the WireGuard configuration directory",
    "Ensure the WireGuard keypair",
)
CONFIGURE_NAMES = (
    "Create WireGuard configuration file (wg0)",
    "Ensure legacy reload-module-on-update is absent",
    "Ensure wg-quick@wg0 has selected state and enabled on boot",
)
SYNC_HANDLER_NAME = "Sync wg-quick@wg0 peers (handler)"
RESTART_HANDLER_NAME = "Restart wg-quick@wg0 (handler)"

BASE_VARS: dict[str, Any] = {
    "address": "10.8.0.1/24",
    "endpoint": "203.0.113.10",
    "mtu": 1420,
    "peers": [
        {
            "public_key": PEER_A,
            "allowed_ips": ["10.8.0.2/32", "fd00::2/128"],
            "endpoint": "203.0.113.20:51821",
            "persistent_keepalive": 25,
        },
        # No ``allowed_ips``: the template's host-route fallback (D8).
        {"public_key": PEER_B, "address": "10.8.0.3"},
    ],
}


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """One Ubuntu target plus an Alpine host the family guard must skip.

    The role variables ride on the entry's ``roles`` mapping under
    ``"wireguard"`` with the model's bare field names, which is what
    ``resolve_vars(WireguardVars, "wireguard", inventory)`` binds. The base
    mapping exercises the non-default branches: an advertised endpoint
    (the ``ListenPort`` gate), an MTU, an explicit-peer-endpoint peer and
    a peer whose allowed-ips come from the address fallback.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"wireguard": dict(BASE_VARS, **overrides)},
    }
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """One RedHat target (dnf branch) plus the skipped Alpine host."""
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.20",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"wireguard": dict(BASE_VARS, **overrides)},
    }
    return [entry, make_inventory()[1]]


def seed(host: SimulatedHost, *, probe_stdout: str = WG_HELP_SYNCCONF) -> None:
    """Pre-state: a stock machine with WireGuard not yet installed."""
    host.apt_packages = {}
    host.apt_update_stamp = None
    host.packages = {}
    host.kernel_modules = {}
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}
    host.services = {}
    host.enabled_services = set()
    host.shell_results[PROBE] = {
        "exit_status": 0,
        "stdout": probe_stdout,
        "stderr": "",
    }


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    probe_stdout: str = WG_HELP_SYNCCONF,
    probe_exit: int = 0,
    marker_present: bool = False,
    private_key: str | None = None,
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded on-target.

    Only the Ubuntu/RedHat entries are seeded; the Alpine host keeps stock
    empty stores so an accidental request on it trips the untouched-store
    assertions. ``private_key`` plants an existing ``wg0.key`` (the key-
    preservation path), and ``marker_present`` seeds the legacy reload
    marker the configure wave removes.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat"):
            seed(host, probe_stdout=probe_stdout)
            host.shell_results[PROBE] = {
                "exit_status": probe_exit,
                "stdout": probe_stdout,
                "stderr": "wg: command not found" if probe_exit else "",
            }
            if marker_present:
                host.remote_files[MARKER] = b"#!/bin/sh\n"
                host.existing_files.add(MARKER)
                host.file_stats[MARKER] = {
                    "user": "root",
                    "group": "root",
                    "mode": 755,
                    "size": 10,
                }
            if private_key is not None:
                data = private_key.encode() + b"\n"
                host.remote_files[WG0_KEY] = data
                host.existing_files.add(WG0_KEY)
                host.file_stats[WG0_KEY] = {
                    "user": "root",
                    "group": "root",
                    "mode": 0o600,
                    "size": len(data),
                }
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts."""
    v = resolve_vars(WireguardVars, "wireguard", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, wireguard(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry
        for entry in report.merged().log
        if entry.name == name and entry.host == host
    )


def names(report: Any, host: str) -> list[str]:
    """Every log entry name for one host, in emission order."""
    return [entry.name for entry in report.merged().log if entry.host == host]


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barriers(report: Any, host: str = "ubuntu") -> list[Any]:
    """The barrier objects *host* parked on, in wave order."""
    return [record.barrier for record in host_records(report, host) if record.barrier]


def waves(report: Any, host: str = "ubuntu") -> list[int]:
    """The distinct wave numbers *host* emitted records in."""
    return sorted({record.wave for record in host_records(report, host)})


def request_kwargs(report: Any, name: str) -> dict:
    """The forwarded keyword arguments of the one planned request called *name*."""
    record = next(
        record
        for record in report.records
        if record.planned is not None and record.planned.request.name == name
    )
    return record.planned.request.kwargs


def config_text(host: SimulatedHost) -> str:
    """What the role installed into ``/etc/wireguard/wg0.conf``."""
    return host.remote_files[WG0_CONF].decode("utf-8")


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_installs_and_configures_wireguard():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The Ubuntu install branch ran: meta-package in, dkms package untouched,
    # cache refreshed, module loaded.
    assert "wireguard" in host.apt_packages
    assert "wireguard-dkms" not in host.apt_packages
    assert host.apt_update_stamp is not None
    assert "wireguard" in host.kernel_modules

    # The keypair wave: directory at 0700, a valid key at 0600.
    assert host.directory_stats[KEY_DIR]["mode"] == 700
    assert WG0_KEY in host.remote_files
    assert host.file_stats[WG0_KEY] == {
        "user": "root",
        "group": "root",
        "mode": 0o600,
        "size": len(host.remote_files[WG0_KEY]),
    }

    # The interface section: merged address, gated ListenPort, MTU, and the
    # real PrivateKey inserted on-target -- the request that built the config
    # never carried it (D3).
    content = config_text(host)
    private = host.remote_files[WG0_KEY].decode().strip()
    assert content.startswith("[Interface]\nAddress = 10.8.0.1/24\n")
    assert f"PrivateKey = {private}\n" in content
    assert "ListenPort = 51820\n" in content
    assert "MTU = 1420\n" in content

    # Peer blocks: the explicit one verbatim, the fallback one as a /32
    # host route (D8).
    assert f"PublicKey = {PEER_A}" in content
    assert "AllowedIPs = 10.8.0.2/32, fd00::2/128" in content
    assert "Endpoint = 203.0.113.20:51821" in content
    assert "PersistentKeepalive = 25" in content
    assert f"PublicKey = {PEER_B}" in content
    assert "AllowedIPs = 10.8.0.3/32" in content

    # The unit came up and was enabled; the spool is gone.
    assert host.services[UNIT] == "active"
    assert UNIT in host.enabled_services
    assert host.wireguard_interfaces == ["wg0"]
    assert [key for key in host.remote_files if key.startswith("/tmp/reemote-wireguard")] == []

    # Every notifying-eligible task changed; the two no-op guards (the absent
    # dkms package, the absent marker) logged unchanged, and the syncconf
    # handler arm ran but found the live peers already in sync -- the service
    # start applied them.
    assert [entry.name for entry in changed_entries(report)] == [
        "Update apt cache",
        "Ensure WireGuard is installed on Debian",
        "Add wireguard module",
        "Ensure the WireGuard configuration directory",
        "Ensure the WireGuard keypair",
        "Create WireGuard configuration file (wg0)",
        "Ensure wg-quick@wg0 has selected state and enabled on boot",
    ]
    assert not entry_named(report, "Remove the obsolete WireGuard DKMS package").changed
    assert not entry_named(report, "Ensure legacy reload-module-on-update is absent").changed
    assert entry_named(report, SYNC_HANDLER_NAME) is not None
    assert not entry_named(report, SYNC_HANDLER_NAME).changed


async def test_one_stream_carries_probe_keypair_and_checkpoint_barriers():
    """Install, keys, configure, handler: one stream, three barriers, four waves."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(report)] == [
        "ActionRequest",
        "FactRequest",
        "CheckpointRequest",
    ]
    assert waves(report) == [0, 1, 2, 3]
    assert names(report, "ubuntu") == [
        *INSTALL_UBUNTU_NAMES,
        *KEYS_NAMES,
        *CONFIGURE_NAMES,
        SYNC_HANDLER_NAME,
    ]
    # The probe is a real action read, once per pass, after the install wave.
    assert hosts["ubuntu"].ran_shells == [PROBE]


# --- the family guard ----------------------------------------------------------


async def test_off_target_host_emits_nothing():
    """An Alpine entry returns before its first yield: no requests, no barriers."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["web1"]

    assert host_records(report, "web1") == []
    assert [e for e in report.merged().log if e.host == "web1"] == []
    assert skipped.remote_files == {}
    assert skipped.ran_shells == []


# --- convergence ----------------------------------------------------------------


async def test_second_pass_converges_on_ubuntu():
    """Re-running over the same hosts changes nothing and queues no handler."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert SYNC_HANDLER_NAME not in names(second, "ubuntu")
    # The handler wave disappears; the three read barriers stay, and the
    # probe re-runs -- barriers are live reads, not cached plan values.
    assert waves(second) == [0, 1, 2]
    assert hosts["ubuntu"].ran_shells == [PROBE, PROBE]

    # The generated key survived the rerun untouched (D3's "preserved there").
    private = hosts["ubuntu"].remote_files[WG0_KEY]
    assert f"PrivateKey = {private.decode().strip()}\n" in config_text(hosts["ubuntu"])


# --- the handler -----------------------------------------------------------------


async def test_probe_without_syncconf_selects_the_restart_arm():
    """The old ``wg`` whose help lacks ``syncconf:`` gets a restart instead."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, probe_stdout=WG_HELP_NO_SYNCCONF)
    report = await run_role(inventory, hosts)

    assert RESTART_HANDLER_NAME in names(report, "ubuntu")
    assert SYNC_HANDLER_NAME not in names(report, "ubuntu")
    assert entry_named(report, RESTART_HANDLER_NAME).changed


async def test_interface_restart_forces_the_restart_arm():
    """``interface_restart: true`` outranks an available syncconf."""
    inventory = make_inventory(interface_restart=True)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert entry_named(report, RESTART_HANDLER_NAME).changed
    assert SYNC_HANDLER_NAME not in names(report, "ubuntu")


async def test_stopped_interface_never_queues_the_handler():
    """Deviation D7: a host asked to stay stopped is left stopped, handler or not.

    Ansible's handler bash started the interface back up even under
    ``wireguard_service_state: stopped``; here the configure wave's own
    service task leaves it inactive and the suppressed handler sends nothing.
    """
    inventory = make_inventory(service_state="stopped", service_enabled=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    # The config still changed, so the checkpoint did notify -- and the
    # handler body still held back.
    assert entry_named(report, "Create WireGuard configuration file (wg0)").changed
    assert SYNC_HANDLER_NAME not in names(report, "ubuntu")
    assert RESTART_HANDLER_NAME not in names(report, "ubuntu")
    host = hosts["ubuntu"]
    assert "wg0" not in host.wireguard_interfaces
    assert host.services.get(UNIT, "inactive") == "inactive"


async def test_legacy_marker_is_removed_when_present():
    """``tasks/main.yml``' unconditional marker removal, with its exact path."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, marker_present=True)
    report = await run_role(inventory, hosts)

    removal = entry_named(report, "Ensure legacy reload-module-on-update is absent")
    assert removal.changed
    assert request_kwargs(report, "Ensure legacy reload-module-on-update is absent")["path"] == MARKER
    assert MARKER not in hosts["ubuntu"].remote_files

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_seeded_private_key_is_preserved_not_rotated():
    """An existing key file is kept; the config carries that exact key."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, private_key=SEEDED_PRIVATE)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert not entry_named(report, "Ensure the WireGuard keypair").changed
    assert host.remote_files[WG0_KEY].decode().strip() == SEEDED_PRIVATE
    assert "PrivateKey = " + SEEDED_PRIVATE in config_text(host)
    # The public-key barrier reports the hash of the preserved private key,
    # the same derivation the simulation's mutator records.
    assert entry_named(report, SYNC_HANDLER_NAME) is not None
    assert host.wireguard_public_keys["wg0"] == hashlib.sha256(
        (SEEDED_PRIVATE + "\n").encode()
    ).hexdigest()


# --- body errors -----------------------------------------------------------------


async def test_probe_failure_raises_after_the_install_wave():
    """A non-zero barrier exit is data, so the body turns it into the error."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, probe_exit=1)
    with pytest.raises(ValueError, match="wg --help probe failed"):
        await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    # The install wave had already applied; nothing after it ran.
    assert "wireguard" in host.apt_packages
    assert WG0_KEY not in host.remote_files
    assert WG0_CONF not in host.remote_files


async def test_missing_address_raises_before_any_request():
    """The role's "one of address/addresses is required" gate is plan-side."""
    inventory = make_inventory(address=None)
    hosts = make_hosts(inventory)
    with pytest.raises(ValueError, match="at least one WireGuard address"):
        await run_role(inventory, hosts)

    assert hosts["ubuntu"].apt_packages == {}
    assert hosts["ubuntu"].ran_shells == []


async def test_peer_without_route_source_raises_before_any_request():
    inventory = make_inventory(peers=[{"public_key": PEER_A}])
    hosts = make_hosts(inventory)
    with pytest.raises(ValueError, match="needs allowed_ips"):
        await run_role(inventory, hosts)

    assert hosts["ubuntu"].apt_packages == {}


async def test_peer_with_invalid_address_raises_before_any_request():
    inventory = make_inventory(peers=[{"public_key": PEER_A, "address": "not-an-ip"}])
    hosts = make_hosts(inventory)
    with pytest.raises(ValueError, match="invalid address"):
        await run_role(inventory, hosts)


# --- the listen-port gate ---------------------------------------------------------


async def test_listen_port_follows_the_endpoint_gate():
    """No advertised endpoint: the module is asked for ``listen_port=None``."""
    inventory = make_inventory(endpoint=None)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    kwargs = request_kwargs(report, "Create WireGuard configuration file (wg0)")
    assert kwargs["listen_port"] is None
    assert "ListenPort" not in config_text(hosts["ubuntu"])

    # An empty string is "no endpoint", the README's own contract (D8).
    inventory = make_inventory(endpoint="")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    assert request_kwargs(report, "Create WireGuard configuration file (wg0)")["listen_port"] is None


# --- the RedHat branch -------------------------------------------------------------


async def test_redhat_first_pass_uses_dnf_and_never_apt():
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert "wireguard-tools" in host.packages
    assert "wireguard" in host.kernel_modules
    logged = names(report, "rocky")
    assert logged[: len(INSTALL_RHEL_NAMES)] == list(INSTALL_RHEL_NAMES)
    assert "Update apt cache" not in logged
    assert "Ensure WireGuard is installed on Debian" not in logged
    # The shared downstream waves and the syncconf handler are family-blind.
    assert logged[len(INSTALL_RHEL_NAMES) :] == [*KEYS_NAMES, *CONFIGURE_NAMES, SYNC_HANDLER_NAME]


async def test_redhat_second_pass_changes_only_the_dnf_metadata_refresh():
    """Faithful, not a bug: ``dnf`` metadata refresh is stateless.

    Ansible's ``dnf`` module reports ``changed`` for ``update_cache`` on
    every run, and reemote's ``dnf.packages(update_cache=True)`` matches
    it. Everything else converges, and -- the point that matters -- the
    converged install still does not notify, so no handler record appears.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    second = await run_role(inventory, hosts)
    assert [entry.name for entry in changed_entries(second)] == [
        "Ensure WireGuard is installed on RHEL"
    ]
    assert SYNC_HANDLER_NAME not in names(second, "rocky")
    assert RESTART_HANDLER_NAME not in names(second, "rocky")


async def test_packages_variable_replaces_the_family_table():
    inventory = make_inventory(packages=["wireguard-tools"])
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    kwargs = request_kwargs(report, "Ensure WireGuard is installed on Debian")
    assert kwargs["packages"] == ("wireguard-tools",)
    assert "wireguard-tools" in hosts["ubuntu"].apt_packages

    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    assert (
        request_kwargs(report, "Ensure WireGuard is installed on RHEL")["packages"]
        == REDHAT_PACKAGES
    )


# --- the dry preview ---------------------------------------------------------------


async def test_dry_preview_stops_at_the_probe_barrier():
    """``dry`` plans wave 0, parks on the probe and applies nothing."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)
    host = hosts["ubuntu"]

    assert report.merged().log == []
    assert host.ran_shells == []
    assert host.apt_packages == {}
    assert WG0_CONF not in host.remote_files
    tree = report.tree(show_commands=True)
    assert "Update apt cache" in tree
    assert "Ensure WireGuard is installed on Debian" in tree


# --- outputs for composing programs -------------------------------------------------


async def test_outputs_publish_the_public_key():
    """``yield from scoped(...)`` returns per-host keys, empty off-target."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    v = resolve_vars(WireguardVars, "wireguard", inventory)
    captured: dict[str, WireguardOutputs] = {}

    def parent(host):
        outputs = yield from scoped("wireguard", wireguard(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    await run_waves(inventory, parent, host_factory=factory)

    assert captured["ubuntu"] == WireguardOutputs(
        interface="wg0", public_key=hosts["ubuntu"].wireguard_public_keys["wg0"]
    )
    # The skipped host still returned outputs (model rule 6), with no key.
    assert captured["web1"] == WireguardOutputs(interface="wg0", public_key="")


# --- the variables model -------------------------------------------------------------


def test_vars_defaults_and_rejects_unknown_names():
    v = WireguardVars()
    assert v.interface == "wg0"
    assert v.port == 51820
    assert v.update_cache is True
    assert v.service_state == "started"
    assert v.peers == ()
    with pytest.raises(ValidationError):
        WireguardVars(wireguard_interface="wg1")  # the prefixed spelling is not the model's


def test_peer_requires_a_public_key():
    with pytest.raises(ValidationError, match="public_key"):
        Peer(public_key="")
    assert Peer(public_key=PEER_A).allowed_ips == ()


# --- the pure half, unit-tested directly -----------------------------------------------


def test_effective_addresses_merges_and_gates():
    assert effective_addresses("10.8.0.1/24", ("10.9.0.1/24",)) == (
        "10.8.0.1/24",
        "10.9.0.1/24",
    )
    assert effective_addresses(None, ("10.9.0.1/24",)) == ("10.9.0.1/24",)
    assert effective_addresses("10.8.0.1/24", ()) == ("10.8.0.1/24",)
    with pytest.raises(ValueError, match="at least one WireGuard address"):
        effective_addresses(None, ())
    # Empty strings count as unset, the role's own truthiness.
    with pytest.raises(ValueError, match="at least one WireGuard address"):
        effective_addresses("", ("",))


def test_listen_port_for_matches_the_template_gate():
    assert listen_port_for(51820, "203.0.113.10") == 51820
    assert listen_port_for(51820, "") is None
    assert listen_port_for(51820, None) is None


def test_has_syncconf_reads_the_role_probe():
    assert has_syncconf(WG_HELP_SYNCCONF)
    assert not has_syncconf(WG_HELP_NO_SYNCCONF)


def test_peer_configs_fall_back_to_host_routes():
    (a,) = peer_configs(
        (Peer(public_key=PEER_A, allowed_ips=("10.8.0.2/32",), endpoint=""),)
    )
    assert a.allowed_ips == ("10.8.0.2/32",)
    assert a.endpoint is None  # "" normalizes to "no endpoint" (D8)

    (b,) = peer_configs((Peer(public_key=PEER_B, address="10.8.0.3"),))
    assert b.allowed_ips == ("10.8.0.3/32",)

    (c,) = peer_configs((Peer(public_key=PEER_B, address="fd00::2"),))
    assert c.allowed_ips == ("fd00::2/128",)

    (d,) = peer_configs((Peer(public_key=PEER_B, address="10.8.0.3/24"),))
    assert d.allowed_ips == ("10.8.0.3/32",)  # the prefix length is the max, not the input


def test_notifying_names_is_the_config_request_alone():
    plan = configure_plan(WireguardVars(address="10.8.0.1/24"), "Ubuntu")
    assert notifying_names(plan) == ("Create WireGuard configuration file (wg0)",)


def test_configure_plan_partitions_the_service_state():
    plan = configure_plan(
        WireguardVars(address="10.8.0.1/24", service_state="restarted"), "Ubuntu"
    )
    assert (plan.running, plan.restarted) == (True, True)

    plan = configure_plan(
        WireguardVars(address="10.8.0.1/24", service_state="stopped"), "Ubuntu"
    )
    assert (plan.running, plan.restarted) == (False, False)
    assert plan.marker_path == MARKER
    assert plan.addresses == ("10.8.0.1/24",)


def test_install_tables_are_frozen():
    assert UBUNTU_PACKAGES == ("wireguard",)
    assert REDHAT_PACKAGES == ("wireguard-tools",)
