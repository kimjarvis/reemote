# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for WireGuard facts, descriptors, operations and simulation."""

import asyncio
import base64
import os
import runpy
import shlex
import shutil
import subprocess
from collections.abc import Generator
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from reemote import (
    CommandError,
    FactCache,
    Host,
    OpContext,
    OperationRequest,
    PrivilegeError,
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
    _PRIVATE_KEY_MISMATCH,
    _PRIVATE_KEY_PLACEHOLDER,
    _parse_config_peers,
    _render_config,
    _spool_path,
    _WireguardConfigTemplate,
    _WireguardFileMetadata,
    _WireguardForwarding,
    _WireguardInstalled,
    _WireguardKeyFile,
    _WireguardPeerConfigChecksum,
)
from tests.simulated_host import SimulatedHost

PRIVATE_KEY = base64.b64encode(bytes(range(32))).decode()
PEER_A = "A" * 43 + "="
PEER_B = "B" * 43 + "="
DUMP = (
    "private-key\tdeadbeef\t51820\toff\n"
    # Peer columns are wireguard-tools' order: key, preshared key, endpoint,
    # allowed ips, latest handshake, transfer rx, transfer tx, keepalive.
    f"{PEER_A}\tsecret\t203.0.113.1:51820\t10.0.0.2/32,fd00::2/128\t1234\t100\t200\t25\n"
    f"{PEER_B}\tsecret\t(none)\t\t0\t0\t0\t0\n"
    "malformed\n"
)
CONFIG = (
    "[Interface]\n"
    "Address = 10.0.0.1/24\n"
    f"PrivateKey = {PRIVATE_KEY}\n"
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


ELEVATION_FLAGS = [
    pytest.param({"sudo": True, "su": False, "doas": False}, id="sudo"),
    pytest.param({"sudo": False, "su": False, "doas": True}, id="doas"),
    pytest.param({"sudo": True, "su": False, "doas": True}, id="doas-sudo"),
]
ELEVATED_FACT_READS = [
    pytest.param(WireguardInterfaces, (), id="interfaces"),
    pytest.param(WireguardPeers, ("wg0",), id="peers"),
    pytest.param(WireguardPublicKey, ("wg0", "/etc/wg keys'"), id="public-key"),
    pytest.param(WireguardConfig, ("wg0", "/etc/wg keys'"), id="raw-config"),
    pytest.param(_WireguardConfigTemplate, ("wg0", "/etc/wg keys'"), id="masked-config"),
    pytest.param(_WireguardFileMetadata, ("/etc/wg keys'/wg0.conf",), id="metadata"),
    pytest.param(_WireguardKeyFile, ("wg0", "/etc/wg keys'"), id="key-file"),
    pytest.param(_WireguardPeerConfigChecksum, ("wg0",), id="checksum"),
]


@pytest.mark.parametrize("privilege", [{}, {"sudo_user": "wg reader", "doas_user": "wg reader"}], ids=["root", "run-as"])
@pytest.mark.parametrize("flags", ELEVATION_FLAGS)
@pytest.mark.parametrize(("fact_class", "args"), ELEVATED_FACT_READS)
async def test_privileged_fact_commands_parse_through_real_builder(privilege, flags, fact_class, args):
    class SyntaxHost(Host):
        async def _run_shell(self, shell):
            syntax = await asyncio.to_thread(
                subprocess.run, ["sh", "-n", "-c", shell],
                capture_output=True, text=True, check=False,
            )
            assert syntax.returncode == 0, syntax.stderr
            tokens = shlex.split(shell)
            prefix = []
            if flags["doas"]:
                prefix.extend(("doas", "-n"))
                if privilege:
                    prefix.extend(("-u", privilege["doas_user"]))
            if flags["sudo"]:
                prefix.append("sudo")
                if privilege:
                    prefix.extend(("-u", privilege["sudo_user"]))
            assert tokens[:len(prefix)] == prefix
            assert tokens[len(prefix):len(prefix) + 2] == ["sh", "-c"]
            assert len(tokens) == len(prefix) + 3
            inner_syntax = await asyncio.to_thread(
                subprocess.run, ["sh", "-n", "-c", tokens[-1]],
                capture_output=True, text=True, check=False,
            )
            assert inner_syntax.returncode == 0, inner_syntax.stderr
            assert PRIVATE_KEY not in shell
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = SyntaxHost(name="syntax", privilege=privilege)
    await fact_class.process(host, *args, **flags)


@pytest.fixture
def elevated_fact_host(tmp_path, monkeypatch):
    """Keep Host's real escalation/error handling; replace only SSH and tools."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool, denial in (
        ("sudo", "sudo: a password is required"),
        ("doas", "doas: authentication failed"),
    ):
        script = bin_dir / tool
        script.write_text(
            '#!/bin/sh\nif [ "$REEMOTE_TEST_DENY" = 1 ]; then\n'
            f"  printf '{denial}\\n' >&2; exit 1\nfi\n"
            'if [ "$1" = -n ]; then shift; fi\n'
            'if [ "$1" = -u ]; then shift 2; fi\n'
            'export REEMOTE_TEST_ELEVATED=1\nexec "$@"\n'
        )
        script.chmod(0o755)
    for tool in ("cat", "stat", "awk"):
        executable = shutil.which(tool)
        assert executable is not None
        script = bin_dir / tool
        script.write_text(
            '#!/bin/sh\n[ "$REEMOTE_TEST_ELEVATED" = 1 ] || exit 93\n'
            'if [ "$REEMOTE_TEST_FAIL_READ" = 1 ]; then\n'
            '  printf "fixture read failure\\n" >&2; exit 74\nfi\n'
            f'exec {shlex.quote(executable)} "$@"\n'
        )
        script.chmod(0o755)
    wg = bin_dir / "wg"
    wg.write_text(
        '#!/bin/sh\n[ "$REEMOTE_TEST_ELEVATED" = 1 ] || exit 93\n'
        'case "$*" in\n'
        'pubkey) IFS= read -r key\n'
        f'  [ "$key" = {shlex.quote(PRIVATE_KEY)} ] || exit 2\n'
        f"  printf '%s\\n' {PEER_A} ;;\n"
        "'show interfaces') printf 'wg0\\n' ;;\n"
        f"'show wg0 dump') printf '%s' {shlex.quote(DUMP)} ;;\n"
        '*) exit 2 ;;\nesac\n'
    )
    wg.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.delenv("REEMOTE_TEST_ELEVATED", raising=False)
    monkeypatch.delenv("REEMOTE_TEST_DENY", raising=False)
    monkeypatch.delenv("REEMOTE_TEST_FAIL_READ", raising=False)

    class ExecutingHost(Host):
        async def _run_shell(self, shell):
            result = await asyncio.to_thread(
                subprocess.run, ["sh", "-c", shell],
                capture_output=True, text=True, check=False,
            )
            return SimpleNamespace(
                exit_status=result.returncode, stdout=result.stdout, stderr=result.stderr
            )

    return ExecutingHost(
        name="local-fact-test", privilege={"sudo_user": "wg reader", "doas_user": "wg reader"}
    )


@pytest.mark.parametrize("flags", ELEVATION_FLAGS)
async def test_elevated_fact_commands_execute_with_quoted_paths(tmp_path, elevated_fact_host, flags):
    key_dir = tmp_path / "wg keys' directory"
    key_dir.mkdir(mode=0o700)
    key_path = key_dir / "wg0.key"
    config_path = key_dir / "wg0.conf"
    key_path.write_text(PRIVATE_KEY + "\n")
    config_path.write_text(CONFIG)
    key_path.chmod(0o600)
    config_path.chmod(0o600)
    host = elevated_fact_host
    args = (host, "wg0", str(key_dir))
    expected_template = CONFIG.replace(f"PrivateKey = {PRIVATE_KEY}", _PRIVATE_KEY_PLACEHOLDER)
    expected_metadata = {"exists": True, "owner": os.getuid(), "group": os.getgid(), "mode": 0o600}
    for _ in range(2):
        assert await WireguardConfig.process(*args, **flags) == CONFIG
        assert await _WireguardConfigTemplate.process(*args, **flags) == expected_template
        assert await _WireguardFileMetadata.process(host, str(config_path), **flags) == expected_metadata
        assert await _WireguardKeyFile.process(*args, **flags) == {**expected_metadata, "valid": True}
        assert await WireguardPublicKey.process(*args, **flags) == PEER_A
        assert await WireguardInterfaces.process(host, **flags) == ["wg0"]
        assert await WireguardPeers.process(host, "wg0", **flags) == WireguardPeers.parse(DUMP.splitlines())
    assert key_path.read_text() == PRIVATE_KEY + "\n"
    assert config_path.read_text() == CONFIG
    assert await WireguardConfig.process(host, "missing", str(key_dir), **flags) is None
    assert await _WireguardConfigTemplate.process(host, "missing", str(key_dir), **flags) is None
    assert await _WireguardFileMetadata.process(host, str(key_dir / "missing.conf"), **flags) == {"exists": False}
    assert await _WireguardKeyFile.process(host, "missing", str(key_dir), **flags) == {"exists": False, "valid": False}
    assert await WireguardPublicKey.process(host, "missing", str(key_dir), **flags) is None
    config_path.write_text("")
    assert await WireguardConfig.process(*args, **flags) == ""
    assert await _WireguardConfigTemplate.process(*args, **flags) == ""


@pytest.mark.parametrize("flags", ELEVATION_FLAGS)
@pytest.mark.parametrize("fact_class", [WireguardConfig, _WireguardConfigTemplate])
async def test_elevated_config_read_failure_is_not_an_empty_file(
    tmp_path, monkeypatch, elevated_fact_host, flags, fact_class,
):
    config_path = tmp_path / "wg0.conf"
    config_path.write_text(CONFIG)
    monkeypatch.setenv("REEMOTE_TEST_FAIL_READ", "1")
    with pytest.raises(CommandError, match="fixture read failure") as error:
        await fact_class.process(elevated_fact_host, "wg0", str(tmp_path), **flags)
    assert error.value.exit_status == 74
    assert PRIVATE_KEY not in str(error.value)
    assert config_path.read_text() == CONFIG


@pytest.mark.parametrize("flags", ELEVATION_FLAGS)
@pytest.mark.parametrize(("fact_class", "args"), ELEVATED_FACT_READS)
async def test_elevated_fact_authentication_failures_are_not_swallowed(
    monkeypatch, elevated_fact_host, flags, fact_class, args,
):
    monkeypatch.setenv("REEMOTE_TEST_DENY", "1")
    with pytest.raises(PrivilegeError):
        await fact_class.process(elevated_fact_host, *args, **flags)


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


def test_peers_parse_reads_keepalive_from_the_last_dump_column():
    """Pin the dump column order, which ends with the keepalive.

    Reading column five as the keepalive made a configured
    ``PersistentKeepalive = 25`` read back as ``0``, so ``sync_peers`` planned
    the same synchronization on every run, and the handshake time and both
    transfer counters were each reported one column away from their meaning.
    """
    row = (
        "the-interface\tnone\t51820\toff\n"
        f"{PEER_A}\t(none)\t203.0.113.1:51820\t10.0.0.2/32\t1700000000\t1024\t4096\t25\n"
    )
    peer = WireguardPeers.parse(row.splitlines())[PEER_A]
    assert peer["latest_handshake"] == 1700000000
    assert peer["transfer_rx"] == 1024
    assert peer["transfer_tx"] == 4096
    assert peer["persistent_keepalive"] == 25
    short = WireguardPeers.parse(
        ["iface\tx\ty\tz", f"{PEER_A}\t(none)\t203.0.113.1:51820\t10.0.0.2/32\t7\n"]
    )[PEER_A]
    assert short["latest_handshake"] == 7
    assert short["persistent_keepalive"] == 0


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
    tokens = shlex.split(command)
    assert tokens[:2] == ["sh", "-c"]
    assert len(tokens) == 3
    assert tokens[2].startswith("if [ -e ") and tokens[2].endswith("; fi")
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


def test_render_config_is_a_deterministic_secret_free_template():
    peers = (WireguardPeerConfig(PEER_A, ("10.0.0.2/32",), persistent_keepalive=0),)
    content = _render_config("wg1", ("10.0.0.1/24", "fd00::1/64"), 51820, 1420, peers, "/etc/wg")
    assert content == (
        "[Interface]\nAddress = 10.0.0.1/24\nAddress = fd00::1/64\n"
        "PrivateKey = @REEMOTE_PRIVATE_KEY@\nListenPort = 51820\nMTU = 1420\n\n[Peer]\n"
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
    assert 'chmod 0600 "$tmp"' in installed.shell()
    assert 'mv -f -- "$tmp" /etc/wireguard/wg0.conf' in installed.shell()
    assert PRIVATE_KEY not in installed.shell()
    assert "chown root:root" in installed.shell()
    assert WireguardConfigRemoveCommand("/etc/wireguard/wg0.conf").shell() == "rm -f -- /etc/wireguard/wg0.conf"
    sync = WireguardSyncPeersCommand("wg0").shell()
    assert "wg syncconf wg0" in sync
    assert "wg-quick strip /etc/wireguard/wg0.conf" in sync
    # The spool is anchored beside the configuration: Ubuntu's AppArmor profile
    # for wg denies it /tmp, so a $TMPDIR spool fails syncconf as root.
    assert "tmp=$(mktemp /etc/wireguard/.wg0.sync.XXXXXX)" in sync
    assert "$(mktemp)" not in sync
    spaced_sync = shlex.split(WireguardSyncPeersCommand("wg0", "/etc/wg keys").shell())[2]
    assert "mktemp '/etc/wg keys/.wg0.sync.XXXXXX'" in spaced_sync
    assert WireguardServiceCommand("wg0", "start").shell() == "systemctl start wg-quick@wg0.service"
    with pytest.raises(ValueError):
        WireguardServiceCommand("wg0", "reload").shell()


def test_sync_peers_spools_the_strip_output_beside_the_config(tmp_path, monkeypatch):
    """The spool wg reads lives in the configuration directory, not $TMPDIR.

    Only ``wg-quick`` and ``wg`` are stubbed: the commands after ``syncconf``
    write a root-owned marker, which is irrelevant to where the spool lands.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    key_dir = tmp_path / "keys with spaces"
    key_dir.mkdir()
    (key_dir / "wg0.conf").write_text("[Interface]\nPrivateKey = secret\n\n[Peer]\nPublicKey = peer\n")
    observed = tmp_path / "observed"
    wg_quick = bin_dir / "wg-quick"
    wg_quick.write_text("#!/bin/sh\nprintf '[Peer]\\nPublicKey = peer\\n'\n")
    wg = bin_dir / "wg"
    wg.write_text(
        '#!/bin/sh\n[ "$1" = syncconf ] || exit 1\n'
        f'printf "%s\\n%s\\n" "$3" "$(stat -c %a "$3")" > {shlex.quote(str(observed))}\n'
    )
    for tool in (wg_quick, wg):
        tool.chmod(0o755)
    tmpdir = tmp_path / "worldtmp"
    tmpdir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("TMPDIR", str(tmpdir))
    shell = WireguardSyncPeersCommand("wg0", str(key_dir)).shell()
    subprocess.run(["sh", "-c", shell], capture_output=True, text=True, check=False)
    spool, mode = observed.read_text().splitlines()
    assert str(PurePosixPath(spool).parent) == str(key_dir)
    assert PurePosixPath(spool).name.startswith(".wg0.sync.")
    assert not spool.endswith(".conf")
    assert int(mode, 8) == 0o600
    assert not list(tmpdir.iterdir())
    assert not list(key_dir.glob(".wg0.sync.*"))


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
    template = CONFIG.replace(f"PrivateKey = {PRIVATE_KEY}", _PRIVATE_KEY_PLACEHOLDER)
    await send_command(host, WireguardConfigUploadCommand(template, dest))
    assert host.remote_files[dest] == template.encode()
    assert PRIVATE_KEY.encode() not in host.remote_files[dest]


@pytest.mark.parametrize("state", ["absent", "private", "public", "symlink", "file-symlink", "foreign"])
async def test_upload_checks_spool_ownership_and_mode_before_transferring(tmp_path, monkeypatch, state):
    parent = tmp_path / "spool's directory"
    dest = parent / "interface.conf"
    if state == "symlink":
        parent.symlink_to(tmp_path, target_is_directory=True)
    elif state != "absent":
        parent.mkdir(mode=0o700)
    if state == "public":
        parent.chmod(0o777)
    if state == "file-symlink":
        dest.symlink_to(tmp_path / "other-file")
    if state == "foreign":
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        stat = bin_dir / "stat"
        stat.write_text('#!/bin/sh\nprintf "foreign-owner\\n"\n')
        stat.chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    uploaded = []

    class TransferHost(Host):
        async def run_shell(self, shell, *, check=False):
            assert check
            result = await asyncio.to_thread(subprocess.run, ["sh", "-c", shell], capture_output=True, text=True, check=False)
            if result.returncode:
                raise CommandError(self.name, shell, result.returncode, result.stderr)
            return result.stdout

        async def upload_file(self, source, target):
            uploaded.append((source.read(), target))

    host = TransferHost(name="local-test")
    command = WireguardConfigUploadCommand("template", str(dest))
    if state in {"absent", "private"}:
        await command.transfer(host)
        assert uploaded == [(b"template", str(dest))]
        assert parent.stat().st_mode & 0o777 == 0o700
    else:
        with pytest.raises(CommandError):
            await command.transfer(host)
        assert not uploaded


@pytest.fixture
def key_install_tools(tmp_path, monkeypatch):
    """Run the real installer shell, stubbing only wg and root-only chown."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wg = bin_dir / "wg"
    wg.write_text(
        '#!/bin/sh\n[ "$1" = pubkey ] || exit 1\nIFS= read -r key\n'
        f'[ "$key" = {shlex.quote(PRIVATE_KEY)} ] || exit 1\n'
        f"printf '%s\\n' {PEER_A}\n"
    )
    wg.chmod(0o755)
    chown = bin_dir / "chown"
    chown.write_text('#!/bin/sh\n[ "$1" = root:root ] && [ -f "$2" ]\n')
    chown.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return bin_dir


@pytest.mark.parametrize("key_dir_name", ["keys", "wg keys' with spaces"])
def test_install_shell_publishes_inline_key_privately(tmp_path, key_install_tools, key_dir_name):
    key_dir = tmp_path / key_dir_name
    key_dir.mkdir()
    dest = key_dir / "wg1.conf"
    dest.write_text("old configuration\n")
    key_file = key_dir / "wg1.key"
    key_file.write_text(PRIVATE_KEY + "\n")
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    spool = spool_dir / "interface.conf"
    template = _render_config("wg1", "10.0.0.1/24", 51820, None, (), str(key_dir))
    spool.write_text(template)
    command = WireguardConfigInstallCommand(str(spool), str(dest))
    assert PRIVATE_KEY not in template + command.shell()
    result = subprocess.run(["sh", "-c", command.shell()], capture_output=True, text=True, check=True)
    assert PRIVATE_KEY not in result.stdout + result.stderr
    assert dest.read_text() == template.replace(_PRIVATE_KEY_PLACEHOLDER, f"PrivateKey = {PRIVATE_KEY}")
    value = next(line.split(" = ", 1)[1] for line in dest.read_text().splitlines() if line.startswith("PrivateKey"))
    assert base64.b64decode(value, validate=True) == bytes(range(32))
    assert dest.stat().st_mode & 0o777 == 0o600
    assert key_file.read_text() == PRIVATE_KEY + "\n"
    assert not spool_dir.exists()
    assert not list(key_dir.glob(".wg1.conf.*"))
    readback = subprocess.run(
        ["sh", "-c", _WireguardConfigTemplate.command("wg1", str(key_dir))],
        capture_output=True, text=True, check=True,
    )
    assert _WireguardConfigTemplate.parse(readback.stdout) == template
    assert PRIVATE_KEY not in readback.stdout + readback.stderr


@pytest.mark.parametrize("failure", ["missing-key", "invalid-key", "missing-placeholder", "duplicate-placeholder", "chown"])
def test_install_shell_failure_preserves_config_and_cleans_temporary(tmp_path, key_install_tools, failure):
    key_dir = tmp_path / "keys"
    key_dir.mkdir()
    dest = key_dir / "wg0.conf"
    dest.write_text("previous configuration\n")
    if failure != "missing-key":
        (key_dir / "wg0.key").write_text("invalid\n" if failure == "invalid-key" else PRIVATE_KEY + "\n")
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    spool = spool_dir / "interface.conf"
    template = _render_config("wg0", None, None, None, (), str(key_dir))
    if failure == "missing-placeholder":
        template = template.replace(_PRIVATE_KEY_PLACEHOLDER, "")
    if failure == "duplicate-placeholder":
        template += _PRIVATE_KEY_PLACEHOLDER + "\n"
    if failure == "chown":
        (key_install_tools / "chown").write_text("#!/bin/sh\nexit 1\n")
    spool.write_text(template)
    result = subprocess.run(
        ["sh", "-c", WireguardConfigInstallCommand(str(spool), str(dest)).shell()],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode != 0
    assert dest.read_text() == "previous configuration\n"
    assert not list(key_dir.glob(".wg0.conf.*"))
    assert spool.read_text() == template
    assert PRIVATE_KEY not in result.stdout + result.stderr


@pytest.mark.parametrize("value", [PRIVATE_KEY, PEER_A, "wg0.key", ""])
async def test_template_readback_masks_keys_and_detects_drift(tmp_path, value):
    (tmp_path / "wg0.key").write_text(PRIVATE_KEY + "\n")
    text = CONFIG.replace(PRIVATE_KEY, value)
    (tmp_path / "wg0.conf").write_text(text)
    result = await asyncio.to_thread(
        subprocess.run,
        ["sh", "-c", _WireguardConfigTemplate.command("wg0", str(tmp_path))],
        capture_output=True, text=True, check=True,
    )
    expected = CONFIG.replace(
        f"PrivateKey = {PRIVATE_KEY}",
        _PRIVATE_KEY_PLACEHOLDER if value == PRIVATE_KEY else _PRIVATE_KEY_MISMATCH,
    )
    assert _WireguardConfigTemplate.parse(result.stdout) == expected
    host = SimulatedHost(name="h", remote_files={
        str(tmp_path / "wg0.key"): (PRIVATE_KEY + "\n").encode(),
        str(tmp_path / "wg0.conf"): text.encode(),
    })
    assert await _WireguardConfigTemplate.process(host, "wg0", str(tmp_path)) == expected
    assert PRIVATE_KEY not in result.stdout


async def test_template_readback_handles_missing_files_without_returning_keys(tmp_path):
    command = _WireguardConfigTemplate.command("wg0", str(tmp_path))
    for content in (None, "", CONFIG):
        if content is not None:
            (tmp_path / "wg0.conf").write_text(content)
        result = await asyncio.to_thread(
            subprocess.run, ["sh", "-c", command],
            capture_output=True, text=True, check=True,
        )
        parsed = _WireguardConfigTemplate.parse(result.stdout)
        expected = content.replace(f"PrivateKey = {PRIVATE_KEY}", _PRIVATE_KEY_MISMATCH) if content else content
        assert parsed == expected
        assert PRIVATE_KEY not in result.stdout + result.stderr


async def test_config_read_and_metadata_follow_requested_privilege():
    template_command = _WireguardConfigTemplate.command()
    metadata_command = _WireguardFileMetadata.command("/etc/wireguard/wg0.conf")
    content = _render_config("wg0", None, None, None, (), "/etc/wireguard")
    host = CannedShellHost({
        template_command: WireguardConfig.MARKER + "\n" + content,
        metadata_command: "present\n0 0 600\n",
    })
    ctx, commands = await materialize(host, op(wireguard.configure_interface, sudo=True, doas=True))
    assert not ctx.changed and not commands
    assert not host.shells
    assert host.privileged_shells == [
        (template_command, {"sudo": True, "su": False, "doas": True}),
        (metadata_command, {"sudo": True, "su": False, "doas": True}),
    ]


@pytest.mark.parametrize("old_key", ["wg0.key", PEER_A, ""])
async def test_configure_repairs_legacy_or_different_key_and_converges(old_key):
    host = SimulatedHost(name="h", remote_files={
        "/etc/wireguard/wg0.key": (PRIVATE_KEY + "\n").encode(),
        "/etc/wireguard/wg0.conf": f"[Interface]\nPrivateKey = {old_key}\n".encode(),
    })
    request = op(wireguard.configure_interface, sudo=True)
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 2
    assert PRIVATE_KEY not in repr(commands)
    for command in commands:
        await send_command(host, command)
    assert host.remote_files["/etc/wireguard/wg0.conf"] == f"[Interface]\nPrivateKey = {PRIVATE_KEY}\n".encode()
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and not commands
    host.remote_files["/etc/wireguard/wg0.key"] = (PEER_A + "\n").encode()
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 2


async def test_configure_missing_key_fails_without_overwriting():
    host = SimulatedHost(name="h", remote_files={"/etc/wireguard/wg0.conf": b"previous\n"})
    _ctx, commands = await materialize(host, op(wireguard.configure_interface))
    await send_command(host, commands[0])
    with pytest.raises(CommandError):
        await send_command(host, commands[1])
    assert host.remote_files["/etc/wireguard/wg0.conf"] == b"previous\n"


async def test_raw_config_example_does_not_print_secrets(tmp_path, monkeypatch, capsys):
    example = Path(__file__).resolve().parents[3] / "examples/modules/wireguard/wireguard_config.py"
    program = runpy.run_path(str(example))
    (tmp_path / "inventory.json").write_text('[{"host": "node", "family": "Ubuntu", "connection": {}}]')
    monkeypatch.chdir(tmp_path)

    async def gather(*args, **kwargs):
        return {"node": CONFIG}

    monkeypatch.setitem(program["main"].__globals__, "gather_fact", gather)
    await program["main"](["--inventory", str(tmp_path / "inventory.json")])
    output = capsys.readouterr().out
    assert PRIVATE_KEY not in output
    assert '"present": true' in output
    assert '"empty": false' in output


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
    host = SimulatedHost(name="h", remote_files={
        "/etc/wireguard/wg0.conf": CONFIG.encode(),
        "/etc/wireguard/wg0.key": (PRIVATE_KEY + "\n").encode(),
    })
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
    host = SimulatedHost(name="h", remote_files={
        "/etc/wireguard/wg0.key": (PRIVATE_KEY + "\n").encode(),
    })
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
    assert PRIVATE_KEY not in repr(commands)
    assert _PRIVATE_KEY_PLACEHOLDER in commands[0].content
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
    log = format_log(report, show_commands=True)
    private = host.remote_files["/etc/wireguard/wg0.key"].decode().strip()
    assert f"PrivateKey = {private}\n" in host.remote_files["/etc/wireguard/wg0.conf"].decode()
    assert len(base64.b64decode(private, validate=True)) == 32
    assert private not in text + log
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
