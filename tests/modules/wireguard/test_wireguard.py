# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for WireGuard facts, descriptors, operations and simulation."""

import os
import shlex
import subprocess
from collections.abc import Generator

import pytest

from reemote import (
    CommandError,
    FactCache,
    Host,
    OpContext,
    OperationRequest,
    UnhashableArgumentError,
    WireguardConfig,
    WireguardConfigInstallCommand,
    WireguardConfigRemoveCommand,
    WireguardConfigUploadCommand,
    WireguardForwardingCommand,
    WireguardInstallCommand,
    WireguardInterfaces,
    WireguardKeypairCommand,
    WireguardMetadataCommand,
    WireguardPeerConfig,
    WireguardPeerInfo,
    WireguardPeers,
    WireguardPublicKey,
    WireguardServiceCommand,
    WireguardServiceState,
    WireguardSyncPeersCommand,
    format_log,
    format_plan,
    op,
    run,
    run_apply,
    run_prepare,
    send_command,
    wireguard,
)
from reemote.modules.wireguard.wireguard import (
    _parse_config_peers,
    _render_config,
    _spool_path,
    _WireguardForwarding,
    _WireguardInstalled,
    _WireguardPeerConfigChecksum,
)
from tests.simulated_host import SimulatedHost

PEER_A = "A" * 43 + "="
PEER_B = "B" * 43 + "="
DUMP = (
    "private-key\tdeadbeef\t51820\toff\n"
    f"{PEER_A}\tsecret\t203.0.113.1:51820\t10.0.0.2/32,fd00::2/128\t25\t1234\t100\t200\n"
    f"{PEER_B}\tsecret\t(none)\t\t0\t0\t0\t0\n"
    "malformed\n"
)
CONFIG = (
    "[Interface]\n"
    "Address = 10.0.0.1/24\n"
    "PrivateKey = wg0.key\n"
    "ListenPort = 51820\n"
    "MTU = 1420\n"
    "\n[Peer]\n"
    f"PublicKey = {PEER_A}\n"
    "AllowedIPs = 10.0.0.2/32, fd00::2/128\n"
    "Endpoint = 203.0.113.1:51820\n"
    "PersistentKeepalive = 25\n"
)


class CannedShellHost(Host):
    """Answer fact shells from a command-keyed map without connecting."""

    def __init__(self, answers: dict[str, str]):
        super().__init__(name="canned")
        self.answers = answers
        self.shells: list[str] = []
        self.check_calls: list[str] = []
        self.failures: dict[str, int] = {}
        self.privileged_shells: list[tuple[str, dict[str, bool]]] = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        if check:
            self.check_calls.append(shell)
            if shell in self.failures:
                raise CommandError(self.name, shell, self.failures[shell], "read failed")
        return self.answers.get(shell, "")

    async def run_shell_privileged(
        self, shell: str, *, sudo=False, su=False, doas=False
    ) -> str:
        self.privileged_shells.append((shell, {"sudo": sudo, "su": su, "doas": doas}))
        return self.answers.get(shell, "")


async def materialize(host: Host, request: OperationRequest):
    ctx = OpContext(
        host=host, facts=FactCache(host, phase="test"),
        sudo=request.sudo.elevates(), su=request.su.elevates(), doas=request.doas.elevates(),
    )
    commands = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    return ctx, commands


# --- Facts -------------------------------------------------------------------


async def test_interfaces_real_transport_and_copying_seam():
    host = CannedShellHost({WireguardInterfaces.COMMAND: "wg0 wg1\n"})
    assert await WireguardInterfaces.process(host) == ["wg0", "wg1"]
    assert await WireguardInterfaces.process(host, sudo=True, doas=True) == ["wg0", "wg1"]
    assert host.privileged_shells == [
        (WireguardInterfaces.COMMAND, {"sudo": True, "su": False, "doas": True})
    ]
    assert WireguardInterfaces.parse([]) == []
    simulated = SimulatedHost(name="h", wireguard_interfaces=["wg0"])
    result = await WireguardInterfaces.process(simulated)
    result.append("wg1")
    assert simulated.wireguard_interfaces == ["wg0"]


async def test_public_key_reads_key_or_live_interface_and_honors_privilege():
    command = WireguardPublicKey.command("wg0")
    assert await WireguardPublicKey.process(CannedShellHost({command: PEER_A + "\n"})) == PEER_A
    assert WireguardPublicKey.parse([]) is None
    assert "/etc/wireguard/wg0.key" in command
    assert "wg pubkey" in command
    simulated = SimulatedHost(name="h", wireguard_public_keys={"wg0": PEER_A})
    assert await WireguardPublicKey.process(simulated) == PEER_A
    host = CannedShellHost({command: PEER_A})
    assert await WireguardPublicKey.process(host, sudo=True, doas=True) == PEER_A
    assert host.privileged_shells == [(command, {"sudo": True, "su": False, "doas": True})]
    assert not host.shells


async def test_public_key_rejects_invalid_interface():
    with pytest.raises(ValueError):
        WireguardPublicKey.command("../wg0")
    with pytest.raises(ValueError):
        WireguardPeers.command("../wg0")


async def test_peers_parse_dump_without_private_material():
    host = CannedShellHost({WireguardPeers.command("wg0"): DUMP})
    peers = await WireguardPeers.process(host)
    assert peers == {
        PEER_A: WireguardPeerInfo(
            allowed_ips=["10.0.0.2/32", "fd00::2/128"],
            endpoint="203.0.113.1:51820",
            persistent_keepalive=25,
            latest_handshake=1234,
            transfer_rx=100,
            transfer_tx=200,
        ),
        PEER_B: WireguardPeerInfo(
            allowed_ips=[], endpoint=None, persistent_keepalive=0,
            latest_handshake=None, transfer_rx=0, transfer_tx=0,
        ),
    }
    assert "private-key" not in repr(peers)
    assert "secret" not in repr(peers)
    assert WireguardPeers.parse([]) == {}
    assert WireguardPeers.parse(["bad\tshort\n", "bad\tkey\tx\ty\tz\tNaN\n"]) == {}
    command = WireguardPeers.command("wg0")
    assert await WireguardPeers.process(host, "wg0", su=True) == peers
    assert host.privileged_shells == [(command, {"sudo": False, "su": True, "doas": False})]


async def test_peers_seam_returns_copies():
    simulated = SimulatedHost(
        name="h",
        wireguard_peers={
            "wg0": {
                PEER_A: WireguardPeerInfo(
                    allowed_ips=["10.0.0.2/32"], endpoint=None,
                    persistent_keepalive=0, latest_handshake=None,
                    transfer_rx=0, transfer_tx=0,
                )
            }
        },
    )
    peers = await WireguardPeers.process(simulated)
    peers[PEER_A]["allowed_ips"].append("fd00::2/128")
    assert simulated.wireguard_peers["wg0"][PEER_A]["allowed_ips"] == ["10.0.0.2/32"]
    assert await WireguardPeers.process(simulated, "other") == {}


async def test_service_state_parses_and_defaults():
    command = WireguardServiceState.command("wg0")
    assert WireguardServiceState.parse(["active\n", "enabled\n"]) == {
        "active": True, "enabled": True, "enablement": "enabled"
    }
    assert WireguardServiceState.parse(["inactive", "disabled"]) == {
        "active": False, "enabled": False, "enablement": "disabled"
    }
    assert WireguardServiceState.parse(["active", "enabled-runtime"]) == {
        "active": True, "enabled": False, "enablement": "enabled-runtime"
    }
    assert await WireguardServiceState.process(CannedShellHost({command: "active\nenabled\n"})) == {
        "active": True, "enabled": True, "enablement": "enabled"
    }
    simulated = SimulatedHost(name="h")
    assert await WireguardServiceState.process(simulated) == {
        "active": False, "enabled": False, "enablement": "disabled"
    }
    simulated.wireguard_service_states["wg0"] = {
        "active": True, "enabled": True, "enablement": "enabled-runtime"
    }
    assert await WireguardServiceState.process(simulated) == {
        "active": True, "enabled": False, "enablement": "enabled-runtime"
    }


async def test_config_marker_parse_and_privileged_read():
    command = WireguardConfig.command("wg0")
    assert command.startswith("if [ -e ") and command.endswith("; fi")
    assert WireguardConfig.parse(f"{WireguardConfig.MARKER}\n") == ""
    assert WireguardConfig.parse("") is None
    assert WireguardConfig.parse(WireguardConfig.MARKER + "\n" + CONFIG) == CONFIG
    host = CannedShellHost({command: WireguardConfig.MARKER + "\n" + CONFIG})
    assert await WireguardConfig.process(host, sudo=True) == CONFIG
    assert host.privileged_shells == [(command, {"sudo": True, "su": False, "doas": False})]
    simulated = SimulatedHost(name="h", remote_files={"/etc/wireguard/wg0.conf": CONFIG.encode()})
    assert await WireguardConfig.process(simulated) == CONFIG
    failed = CannedShellHost({command: WireguardConfig.MARKER + "\n"})
    failed.failures[command] = 1
    with pytest.raises(CommandError):
        await WireguardConfig.process(failed)
    assert failed.check_calls == [command]


async def test_private_install_and_forwarding_facts_are_offline():
    installed = SimulatedHost(name="h")
    assert await _WireguardInstalled.process(installed) is False
    assert await _WireguardForwarding.process(installed) is False
    installed.wireguard_installed = True
    installed.wireguard_ip_forward = True
    assert await _WireguardInstalled.process(installed) is True
    assert await _WireguardForwarding.process(installed) is True
    assert _WireguardInstalled.parse(["yes"]) is True
    assert _WireguardForwarding.parse(["0"]) is False


# --- Config helpers and descriptors -----------------------------------------


def test_config_parser_ignores_interface_and_rejects_preshared_key():
    peers = _parse_config_peers(CONFIG)
    assert peers[PEER_A] == WireguardPeerConfig(
        PEER_A, ("10.0.0.2/32", "fd00::2/128"), "203.0.113.1:51820", 25
    )
    assert _parse_config_peers(None) == {}
    with pytest.raises(ValueError, match="preshared keys are not supported"):
        _parse_config_peers(CONFIG + f"\n[Peer]\nPublicKey = {PEER_B}\nPresharedKey = secret\n")


def test_render_config_is_deterministic_and_uses_custom_key_dir():
    peers = (WireguardPeerConfig(PEER_A, ("10.0.0.2/32",), persistent_keepalive=0),)
    content = _render_config("wg1", ("10.0.0.1/24", "fd00::1/64"), 51820, 1420, peers, "/etc/wg")
    assert content == (
        "[Interface]\nAddress = 10.0.0.1/24\nAddress = fd00::1/64\n"
        "PrivateKey = wg1.key\nListenPort = 51820\nMTU = 1420\n\n[Peer]\n"
        f"PublicKey = {PEER_A}\nAllowedIPs = 10.0.0.2/32\nPersistentKeepalive = 0\n"
    )


def test_descriptors_are_hashable_and_render_privileged_commands():
    from reemote.drivers import command_shell

    install = WireguardInstallCommand()
    assert "apt-get install -y wireguard wireguard-tools" in install.shell()
    assert "dnf install -y wireguard-tools" in install.shell()
    assert hash(install) == hash(WireguardInstallCommand())
    assert WireguardForwardingCommand().shell() == "sysctl -w net.ipv4.ip_forward=1"
    key = WireguardKeypairCommand("wg0")
    assert "umask 077" in key.shell()
    assert "mktemp" in key.shell()
    assert "wg genkey > \"$tmp\"" in key.shell()
    assert 'ln -- "$tmp" /etc/wireguard/wg0.key' in key.shell()
    assert "chown 0:0" in key.shell() and "mv --" not in key.shell()
    spaced = WireguardKeypairCommand("wg0", "/etc/wg keys")
    spaced_inner = shlex.split(spaced.shell())[2]
    assert "mktemp '/etc/wg keys/.wg0.key.XXXXXX'" in spaced_inner
    assert 'ln -- "$tmp" \'/etc/wg keys/wg0.key\'' in spaced_inner
    assert WireguardMetadataCommand("/etc/wireguard/wg0.key").shell().startswith("sh -c ")
    assert command_shell(key, sudo=True).startswith("sudo sh -c ")
    upload = WireguardConfigUploadCommand(CONFIG, _spool_path("/etc/wireguard/wg0.conf"))
    assert not hasattr(upload, "shell")
    assert "scp <wireguard config>" in str(upload)
    installed = WireguardConfigInstallCommand(upload.dest, "/etc/wireguard/wg0.conf")
    assert "chmod 0600 /etc/wireguard/wg0.conf" in installed.shell()
    assert "chown root:root" in installed.shell()
    assert WireguardConfigRemoveCommand("/etc/wireguard/wg0.conf").shell() == "rm -f -- /etc/wireguard/wg0.conf"
    sync = WireguardSyncPeersCommand("wg0").shell()
    assert "wg syncconf wg0" in sync
    assert "wg-quick strip /etc/wireguard/wg0.conf" in sync
    assert "mktemp" in sync
    assert WireguardServiceCommand("wg0", "start").shell() == "systemctl start wg-quick@wg0.service"
    with pytest.raises(ValueError):
        WireguardServiceCommand("wg0", "reload").shell()


def test_keypair_shell_never_replaces_an_existing_key(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wg = bin_dir / "wg"
    wg.write_text("#!/bin/sh\nprintf 'generated-private-key\\n'\n")
    wg.chmod(0o755)
    chown = bin_dir / "chown"
    chown.write_text("#!/bin/sh\nexit 0\n")
    chown.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    key_dir = tmp_path / "keys with spaces"
    key_dir.mkdir()
    path = key_dir / "wg0.key"
    path.write_bytes(b"existing-private-key\n")
    subprocess.run(["sh", "-c", WireguardKeypairCommand("wg0", str(key_dir)).shell()], check=True)
    assert path.read_bytes() == b"existing-private-key\n"
    path.unlink()
    subprocess.run(["sh", "-c", WireguardKeypairCommand("wg0", str(key_dir)).shell()], check=True)
    assert path.read_bytes() == b"generated-private-key\n"
    assert path.stat().st_mode & 0o777 == 0o600


async def test_transfer_spools_content_offline():
    host = SimulatedHost(name="h")
    dest = _spool_path("/etc/wireguard/wg0.conf")
    await send_command(host, WireguardConfigUploadCommand(CONFIG, dest))
    assert host.remote_files[dest] == CONFIG.encode()


# --- Operations --------------------------------------------------------------


async def test_install_wireguard_is_idempotent_and_mutates_simulation():
    host = SimulatedHost(name="h")
    request = op(wireguard.install_wireguard, ip_forward=True)
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert commands == [WireguardInstallCommand(), WireguardForwardingCommand()]
    assert "not installed" in ctx.reason
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert commands == []
    assert "WireGuard tools already installed; IPv4 forwarding already enabled" == ctx.reason


async def test_ensure_keypair_preserves_existing_and_generates_once():
    host = SimulatedHost(name="h")
    request = op(wireguard.ensure_keypair)
    ctx, commands = await materialize(host, request)
    assert ctx.changed and commands == [WireguardKeypairCommand("wg0", "/etc/wireguard")]
    await send_command(host, commands[0])
    public = host.wireguard_public_keys["wg0"]
    private = host.remote_files["/etc/wireguard/wg0.key"]
    assert host.file_stats["/etc/wireguard/wg0.key"]["mode"] == 0o600
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    await send_command(host, WireguardKeypairCommand("wg0"))
    assert host.wireguard_public_keys["wg0"] == public
    assert host.remote_files["/etc/wireguard/wg0.key"] == private


async def test_ensure_keypair_rejects_live_key_without_private_file():
    host = SimulatedHost(
        name="h", wireguard_interfaces=["wg0"], wireguard_public_keys={"wg0": PEER_A}
    )
    with pytest.raises(ValueError, match="refusing to generate a different private key"):
        await materialize(host, op(wireguard.ensure_keypair))
    host.remote_files["/etc/wireguard/wg0.key"] = b""
    with pytest.raises(ValueError, match="not a valid WireGuard private key"):
        await materialize(host, op(wireguard.ensure_keypair))


async def test_ensure_keypair_preserves_seeded_file_and_reconciles_metadata():
    private = b"seeded-private-key\n"
    host = SimulatedHost(name="h", remote_files={"/etc/wireguard/wg0.key": private})
    await send_command(host, WireguardKeypairCommand("wg0"))
    assert host.remote_files["/etc/wireguard/wg0.key"] == private
    assert host.wireguard_public_keys["wg0"]
    ctx, commands = await materialize(host, op(wireguard.ensure_keypair))
    assert ctx.changed and commands == [WireguardMetadataCommand("/etc/wireguard/wg0.key")]
    await send_command(host, commands[0])
    assert host.remote_files["/etc/wireguard/wg0.key"] == private
    ctx, commands = await materialize(host, op(wireguard.ensure_keypair))
    assert not ctx.changed and commands == []


async def test_configure_interface_reconciles_metadata_without_rewriting():
    host = SimulatedHost(name="h", remote_files={"/etc/wireguard/wg0.conf": CONFIG.encode()})
    host.file_stats["/etc/wireguard/wg0.conf"] = {
        "user": "nobody", "group": "nogroup", "mode": 0o644
    }
    request = op(
        wireguard.configure_interface,
        address="10.0.0.1/24", listen_port=51820, mtu=1420,
        peers=(WireguardPeerConfig(PEER_A, ("10.0.0.2/32", "fd00::2/128"), "203.0.113.1:51820", 25),),
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed and commands == [WireguardMetadataCommand("/etc/wireguard/wg0.conf")]
    await send_command(host, commands[0])
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    assert host.remote_files["/etc/wireguard/wg0.conf"] == CONFIG.encode()


async def test_configure_interface_installs_then_converges_and_removes_only_config():
    host = SimulatedHost(name="h")
    peers = (WireguardPeerConfig(PEER_A, ("10.0.0.2/32", "fd00::2/128"), "203.0.113.1:51820", 25),)
    request = op(
        wireguard.configure_interface,
        address="10.0.0.1/24", listen_port=51820, mtu=1420, peers=peers,
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert len(commands) == 2
    assert isinstance(commands[0], WireguardConfigUploadCommand)
    assert isinstance(commands[1], WireguardConfigInstallCommand)
    for command in commands:
        await send_command(host, command)
    assert host.remote_files["/etc/wireguard/wg0.conf"] == CONFIG.encode()
    assert host.file_stats["/etc/wireguard/wg0.conf"]["mode"] == 0o600
    assert host.file_stats["/etc/wireguard/wg0.conf"]["user"] == "root"
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    await send_command(host, WireguardKeypairCommand("wg0"))
    ctx, commands = await materialize(host, op(wireguard.configure_interface, present=False))
    assert ctx.changed and commands == [WireguardConfigRemoveCommand("/etc/wireguard/wg0.conf")]
    await send_command(host, commands[0])
    assert "/etc/wireguard/wg0.key" in host.remote_files
    assert await WireguardConfig.process(host) is None
    ctx, commands = await materialize(host, op(wireguard.configure_interface, present=False))
    assert not ctx.changed and commands == []


async def test_configure_requires_hashable_peer_tuple():
    with pytest.raises(UnhashableArgumentError):
        op(wireguard.configure_interface, peers=[WireguardPeerConfig(PEER_A)])


async def test_sync_peers_only_runs_for_active_config_and_drift():
    host = SimulatedHost(name="h")
    request = op(wireguard.sync_peers)
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    host.wireguard_interfaces = ["wg0"]
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and "configuration absent" in ctx.reason
    host.remote_files["/etc/wireguard/wg0.conf"] = CONFIG.encode()
    ctx, commands = await materialize(host, request)
    assert ctx.changed and commands == [WireguardSyncPeersCommand("wg0", "/etc/wireguard")]
    await send_command(host, commands[0])
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    assert "without restarting" not in ctx.reason


async def test_sync_peers_normalizes_order_and_disabled_keepalive():
    host = SimulatedHost(
        name="h", wireguard_interfaces=["wg0"],
        wireguard_peers={"wg0": {PEER_A: WireguardPeerInfo(
            allowed_ips=["fd00::2/128", "10.0.0.2/32"],
            endpoint="203.0.113.1:51820", persistent_keepalive=25,
            latest_handshake=None, transfer_rx=0, transfer_tx=0,
        )}},
        remote_files={"/etc/wireguard/wg0.conf": CONFIG.encode()},
    )
    ctx, commands = await materialize(host, op(wireguard.sync_peers))
    assert not ctx.changed and commands == []
    host.wireguard_peers["wg0"][PEER_A]["persistent_keepalive"] = 0
    ctx, commands = await materialize(host, op(wireguard.sync_peers))
    assert ctx.changed and len(commands) == 1


async def test_sync_peers_uses_requested_privilege_for_live_facts():
    command = WireguardConfig.command("wg0")
    host = CannedShellHost({
        WireguardInterfaces.COMMAND: "wg0\n",
        WireguardPeers.command("wg0"): "\n".join(DUMP.splitlines()[:2]) + "\n",
        command: WireguardConfig.MARKER + "\n" + CONFIG,
    })
    ctx, commands = await materialize(host, op(wireguard.sync_peers, sudo=True, doas=True))
    assert not ctx.changed and commands == []
    assert {shell for shell, _flags in host.privileged_shells} == {
        WireguardInterfaces.COMMAND, WireguardPeers.command("wg0"), command
    }
    assert all(flags == {"sudo": True, "su": False, "doas": True} for _shell, flags in host.privileged_shells)


async def test_sync_peers_reads_hostname_checksum_with_requested_privilege():
    import hashlib

    text = CONFIG.replace("203.0.113.1:51820", "vpn.example.test:51820")
    checksum_command = _WireguardPeerConfigChecksum.command("wg0")
    host = CannedShellHost({
        WireguardInterfaces.COMMAND: "wg0\n",
        WireguardPeers.command("wg0"): "\n".join(DUMP.splitlines()[:2]) + "\n",
        WireguardConfig.command("wg0"): WireguardConfig.MARKER + "\n" + text,
        checksum_command: hashlib.sha256(text.encode()).hexdigest() + "\n",
    })
    ctx, commands = await materialize(host, op(wireguard.sync_peers, sudo=True))
    assert not ctx.changed and commands == []
    assert (checksum_command, {"sudo": True, "su": False, "doas": False}) in host.privileged_shells


async def test_sync_peers_rejects_preshared_key_config():
    host = SimulatedHost(name="h", wireguard_interfaces=["wg0"])
    host.remote_files["/etc/wireguard/wg0.conf"] = (
        CONFIG + f"\n[Peer]\nPublicKey = {PEER_B}\nPresharedKey = secret\n"
    ).encode()
    with pytest.raises(ValueError, match="preshared keys are not supported"):
        await materialize(host, op(wireguard.sync_peers))


async def test_sync_peers_hostname_endpoints_converge_with_applied_checksum():
    import hashlib

    text = CONFIG.replace("203.0.113.1:51820", "vpn.example.test:51820")
    live = WireguardPeerInfo(
        allowed_ips=["10.0.0.2/32", "fd00::2/128"],
        endpoint="203.0.113.1:51820", persistent_keepalive=25,
        latest_handshake=None, transfer_rx=0, transfer_tx=0,
    )
    host = SimulatedHost(
        name="h", wireguard_interfaces=["wg0"],
        wireguard_peers={"wg0": {PEER_A: live}},
        remote_files={"/etc/wireguard/wg0.conf": text.encode()},
    )
    request = op(wireguard.sync_peers)
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 1
    await send_command(host, commands[0])
    host.wireguard_peers["wg0"][PEER_A]["endpoint"] = "203.0.113.1:51820"
    assert host.wireguard_peer_config_checksums["wg0"] == hashlib.sha256(text.encode()).hexdigest()
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    host.wireguard_peers["wg0"][PEER_A]["persistent_keepalive"] = 0
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 1
    host.remote_files["/etc/wireguard/wg0.conf"] = text.replace(
        "vpn.example.test", "other.example.test"
    ).encode()
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 1


async def test_manage_service_reconciles_and_restarts_only_active():
    host = SimulatedHost(name="h")
    request = op(wireguard.manage_service)
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert commands == [
        WireguardServiceCommand("wg0", "start"),
        WireguardServiceCommand("wg0", "enable"),
    ]
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(host, op(wireguard.manage_service, restarted=True))
    assert ctx.changed and commands == [WireguardServiceCommand("wg0", "restart")]
    ctx, commands = await materialize(host, op(wireguard.manage_service, running=False, enabled=False))
    assert commands == [
        WireguardServiceCommand("wg0", "stop"),
        WireguardServiceCommand("wg0", "disable"),
    ]
    with pytest.raises(ValueError):
        await materialize(host, op(wireguard.manage_service, running=False, restarted=True))


async def test_manage_service_promotes_runtime_enablement_to_persistent():
    host = SimulatedHost(name="h", wireguard_service_states={
        "wg0": {"active": True, "enabled": True, "enablement": "enabled-runtime"}
    })
    ctx, commands = await materialize(host, op(wireguard.manage_service))
    assert ctx.changed and commands == [WireguardServiceCommand("wg0", "enable")]
    await send_command(host, commands[0])
    assert await WireguardServiceState.process(host) == {
        "active": True, "enabled": True, "enablement": "enabled"
    }
    ctx, commands = await materialize(host, op(wireguard.manage_service))
    assert not ctx.changed and commands == []


async def test_restart_inactive_starts_it():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(wireguard.manage_service, restarted=True))
    assert ctx.changed
    assert commands[0] == WireguardServiceCommand("wg0", "start")
    await send_command(host, commands[0])
    assert host.wireguard_interfaces == ["wg0"]


# --- End-to-end and exports --------------------------------------------------


def deploy_node(host: Host) -> Generator[OperationRequest]:
    yield op(wireguard.install_wireguard, name="Install WireGuard", ip_forward=True, sudo=True)
    yield op(wireguard.ensure_keypair, name="Ensure keypair", sudo=True)
    yield op(
        wireguard.configure_interface,
        name="Configure wg0",
        address="10.0.0.1/24",
        listen_port=51820,
        mtu=1420,
        peers=(WireguardPeerConfig(PEER_A, ("10.0.0.2/32",), "203.0.113.1:51820", 25),),
        sudo=True,
    )
    yield op(wireguard.sync_peers, name="Sync peers", sudo=True)
    yield op(wireguard.manage_service, name="Start wg0", sudo=True)


async def test_run_prepare_apply_dry_and_second_pass_convergence():
    host = SimulatedHost(name="web1", wireguard_interfaces=["wg0"])
    runtimes, plans = await run_prepare([host], deploy_node)
    text = format_plan(plans)
    assert "Install WireGuard" in text and "Configure wg0" in text
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report)
    assert "sudo sh -c" in log
    assert "wg syncconf wg0" in log
    assert "systemctl start wg-quick@wg0.service" in log
    assert host.wireguard_installed and host.wireguard_ip_forward
    assert host.wireguard_peers["wg0"][PEER_A]["allowed_ips"] == ["10.0.0.2/32"]
    INVENTORY = [{"host": "web1", "family": "Ubuntu", "connection": {}}]
    dry_plans, _report, _hosts = await run(
        INVENTORY, deploy_node, host_factory=lambda entry: host, dry=True
    )
    assert all(
        not plan.changed
        for host_plans in dry_plans.values()
        for plan in host_plans
    )
    _plans, report, _hosts = await run(
        INVENTORY, deploy_node, host_factory=lambda entry: host
    )
    assert all(not entry.changed for entry in report.log)


def test_exports_keep_operations_namespace_only():
    import reemote

    assert reemote.WireguardInterfaces is wireguard.WireguardInterfaces
    assert reemote.WireguardPeerConfig is wireguard.WireguardPeerConfig
    assert reemote.WireguardMetadataCommand is wireguard.WireguardMetadataCommand
    assert reemote.wireguard is wireguard
    assert wireguard.configure_interface is wireguard.wireguard.configure_interface
    assert not hasattr(reemote, "configure_interface")
    assert "wireguard" in reemote.__all__
