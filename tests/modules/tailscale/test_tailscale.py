# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for Tailscale harness-inexpressible behaviour.

Parsing, command rendering, operation branches and elevation output live in
the native fixtures under ``tests/fixtures/modules/tailscale``; these tests
keep the SimulatedHost seams and copy isolation, transport error mapping,
descriptor contracts, secret-spool transfer/cleanup, plan/log redaction,
unknown ``**kwargs`` absorption and multi-step ``run`` convergence.
"""

import asyncio
import json
import os
import re
import shlex
import stat
import subprocess
from collections.abc import Generator
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest

import reemote
from reemote import (
    Host,
    OperationRequest,
    Privilege,
    format_log,
    format_plan,
    op,
    tailscale,
)
from reemote.core import FactCache, OpContext
from reemote.drivers import command_shell, gather_fact, run, send_command
from reemote.hosts import CommandNotFoundError, HostConnectionError
from reemote.modules.tailscale.tailscale import (
    TailscaleAuthenticateCommand,
    TailscaleAuthUploadCommand,
    TailscaleConnectionCommand,
    TailscaleIPs,
    TailscalePeerCount,
    TailscalePrefs,
    TailscaleSetCommand,
    TailscaleStatus,
    _auth_spool,
)
from tests.simulated_host import SimulatedHost

STATUS = json.dumps(
    {
        "BackendState": "Running",
        "Self": {
            "DNSName": "node.example.ts.net.",
            "TailscaleIPs": ["100.64.0.1", "fd7a:115c:a1e0::1"],
            "Online": True,
        },
        "CurrentTailnet": {"Name": "example.ts.net"},
        "Peer": {
            "peer-a": {"Online": True},
            "peer-b": {"Online": False},
        },
    }
)
STATUS_INFO = {
    "backend_state": "Running",
    "self_dns_name": "node.example.ts.net.",
    "tailscale_ips": ["100.64.0.1", "fd7a:115c:a1e0::1"],
    "current_tailnet": "example.ts.net",
    "online": True,
}
PREFS_INFO = {
    "advertise_routes": ["192.0.2.0/24", "198.51.100.0/24"],
    "advertise_exit_node": False,
    "accept_routes": True,
    "accept_dns": True,
    "shields_up": False,
    "ssh_enabled": True,
    "want_running": True,
}
INVENTORY = [
    {
        "host": "node",
        "family": "Ubuntu",
        "connection": {"key_path": "~/.ssh/id_ed25519"},
    }
]


class CannedHost(Host):
    """Answer one or both transport tiers with canned JSON and exit status."""

    def __init__(self, stdout: str = STATUS, exit_status: int = 0, stderr: str = ""):
        super().__init__(name="canned")
        self.stdout = stdout
        self.exit_status = exit_status
        self.stderr = stderr
        self.shells: list[str] = []
        self.privileged: list[tuple[str, dict[str, bool]]] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return self.stdout

    async def run_shell_privileged_result(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> SimpleNamespace:
        self.privileged.append((shell, {"sudo": sudo, "su": su, "doas": doas}))
        return SimpleNamespace(
            stdout=self.stdout, stderr=self.stderr, exit_status=self.exit_status
        )


class LocalHost(Host):
    """Execute transfer-preparation shells locally and upload to a temp path."""

    async def run_shell(self, shell: str) -> str:
        completed = await asyncio.to_thread(
            subprocess.run,
            shell,
            shell=True,
            capture_output=True,
            text=True,
            check=True,
        )
        return completed.stdout

    async def upload_file(self, src, remote: str) -> None:
        Path(remote).write_bytes(src.read())


async def materialize(host: Host, request: OperationRequest):
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="test"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    commands = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    return ctx, commands


def running_host(**kwargs) -> SimulatedHost:
    host = SimulatedHost(name="node", **kwargs)
    host.tailscale_status.update(STATUS_INFO)
    host.elevated_tailscale_status.update(STATUS_INFO)
    host.tailscale_ips[:] = STATUS_INFO["tailscale_ips"]
    host.elevated_tailscale_ips[:] = STATUS_INFO["tailscale_ips"]
    host.tailscale_peer_count = 2
    host.elevated_tailscale_peer_count = 2
    host.tailscale_prefs.update(PREFS_INFO)
    host.elevated_tailscale_prefs.update(PREFS_INFO)
    return host


def factory(entry: dict) -> SimulatedHost:
    return SimulatedHost.from_inventory(entry)


# --- Facts: SimulatedHost seams, error mapping and gather_fact ----------------


@pytest.mark.parametrize(
    ("fact", "seam", "value", "mutated"),
    [
        (TailscaleStatus, "tailscale_status", STATUS_INFO, ("tailscale_ips",)),
        (TailscaleIPs, "tailscale_ips", ["100.64.0.1"], None),
        (TailscalePeerCount, "tailscale_peer_count", 2, None),
        (TailscalePrefs, "tailscale_prefs", PREFS_INFO, ("advertise_routes",)),
    ],
)
async def test_seam_reads_are_copies(fact, seam, value, mutated):
    host = SimulatedHost(name="h", **{seam: value})
    result = await fact.process(host)
    assert result == value
    if mutated:
        if isinstance(result, dict):
            result[mutated[0]].append("changed")
        else:
            result.append("changed")
        assert getattr(host, seam) == value


async def test_elevated_seams_are_separate_from_login_identity():
    host = SimulatedHost(name="h")
    host.tailscale_status["backend_state"] = "Running"
    host.elevated_tailscale_status["backend_state"] = "Stopped"
    assert (await TailscaleStatus.process(host))["backend_state"] == "Running"
    assert (await TailscaleStatus.process(host, sudo=True))[
        "backend_state"
    ] == "Stopped"


async def test_elevated_read_maps_missing_command_to_not_found():
    host = CannedHost("", exit_status=127)
    with pytest.raises(CommandNotFoundError, match="command not found"):
        await TailscalePrefs.process(host, sudo=True)
    assert host.privileged == [
        ("tailscale debug prefs", {"sudo": True, "su": False, "doas": False})
    ]


@pytest.mark.parametrize(
    "stderr",
    [
        "sudo: 'tailscale': command not found",
        "sudo: tailscale: command not found",
        "doas: tailscale: not found",
    ],
)
async def test_elevated_read_maps_wrapper_exit_one_absence_to_not_found(stderr):
    # sudo and doas resolve the wrapped command themselves and exit 1, not the
    # shell's 127. Treating only 127 as absence let an uninstalled CLI arrive as
    # an empty document, which parses to backend_state "Unknown" and made
    # ensure_authenticated ask for an auth key on a host with no tailscale.
    host = CannedHost("", exit_status=1, stderr=stderr)
    with pytest.raises(CommandNotFoundError, match=stderr):
        await TailscaleStatus.process(host, sudo=True)


async def test_fact_gather_preserves_host_order():
    hosts = [CannedHost(), CannedHost("{}")]
    hosts[1].name = "second"
    assert await gather_fact(hosts, TailscalePeerCount) == {"canned": 2, "second": 0}


@pytest.mark.parametrize(
    "error",
    [
        CommandNotFoundError("tailscale", 127, "", "not found"),
        HostConnectionError([]),
    ],
)
async def test_fact_transport_errors_propagate(error):
    class BrokenHost(Host):
        async def run_shell(self, shell: str) -> str:
            raise error

    with pytest.raises(type(error), match=re.escape(str(error))):
        await TailscaleStatus.process(BrokenHost(name="broken"))


# --- Descriptors and secret handling -----------------------------------------


def test_descriptors_are_frozen_and_hashable():
    descriptors = [
        TailscaleAuthUploadCommand(auth_key="secret", dest="/tmp/key"),
        TailscaleAuthenticateCommand(spool="/tmp/key"),
        TailscaleConnectionCommand(action="up"),
        TailscaleSetCommand(flags=("--ssh=true",)),
    ]
    assert len(set(descriptors)) == len(descriptors)
    with pytest.raises(FrozenInstanceError):
        descriptors[0].dest = "/tmp/other"


def test_auth_spool_path_is_key_specific_and_secret_free():
    first = _auth_spool("secret-one")
    assert first.startswith("/tmp/reemote-tailscale-auth-")
    assert "secret-one" not in first
    assert first != _auth_spool("secret-two")


def test_auth_upload_redacts_secret_and_is_not_elevated():
    cmd = TailscaleAuthUploadCommand(auth_key="top-secret", dest="/tmp/key")
    assert "top-secret" not in str(cmd)
    assert command_shell(cmd, sudo=True) == str(cmd)
    assert not hasattr(cmd, "shell")


async def test_auth_upload_creates_private_spool(tmp_path):
    dest = tmp_path / "private" / "authkey"
    cmd = TailscaleAuthUploadCommand(auth_key="top-secret", dest=str(dest))
    await cmd.transfer(LocalHost(name="local"))
    assert dest.read_text() == "top-secret"
    assert stat.S_IMODE(dest.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600


@pytest.mark.parametrize("returncode", [0, 23])
def test_authenticate_quotes_options_and_cleans_spool_on_every_exit(
    tmp_path, returncode
):
    spool = tmp_path / "private" / "authkey"
    spool.parent.mkdir()
    spool.write_text("top-secret")
    args_file = tmp_path / "args"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "tailscale"
    fake.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$@" > "$TAILSCALE_TEST_ARGS"\n'
        'cat "$TAILSCALE_TEST_KEY" >/dev/null || exit 99\n'
        'exit "$TAILSCALE_TEST_RC"\n'
    )
    fake.chmod(0o755)
    cmd = TailscaleAuthenticateCommand(
        spool=str(spool),
        hostname="node; touch injected",
        login_server="https://login.example.ts.net",
        advertise_tags=("tag:one", "tag:two"),
    )
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "TAILSCALE_TEST_ARGS": str(args_file),
        "TAILSCALE_TEST_KEY": str(spool),
        "TAILSCALE_TEST_RC": str(returncode),
    }
    completed = subprocess.run(cmd.shell(), shell=True, env=env, check=False)
    assert completed.returncode == returncode
    assert args_file.read_text().splitlines() == [
        "up",
        f"--authkey=file:{spool}",
        "--hostname=node; touch injected",
        "--login-server=https://login.example.ts.net",
        "--advertise-tags=tag:one,tag:two",
    ]
    assert not spool.parent.exists()
    assert not (tmp_path / "injected").exists()
    assert "top-secret" not in cmd.shell()


# --- ensure_authenticated ------------------------------------------------------


async def test_authenticate_elevated_read_and_apply_use_root_store():
    host = SimulatedHost(name="h")
    host.tailscale_status["backend_state"] = "Running"
    host.elevated_tailscale_status["backend_state"] = "NeedsLogin"
    ctx, commands = await materialize(
        host, op(tailscale.ensure_authenticated, auth_key="secret", sudo=True)
    )
    assert ctx.changed and len(commands) == 2
    await send_command(host, commands[0])
    await send_command(host, commands[1], sudo=True)
    assert host.elevated_tailscale_status["backend_state"] == "Running"
    assert host.tailscale_status["backend_state"] == "Running"
    assert _auth_spool("secret") not in host.remote_files


async def test_authenticate_apply_plan_and_log_never_expose_key():
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            tailscale.ensure_authenticated,
            name="Authenticate",
            auth_key="top-secret",
            sudo=True,
        )

    plans, report, hosts = await run(INVENTORY, deploy, host_factory=factory)
    assert report is not None
    rendered = format_plan(plans) + format_log(report, show_commands=True)
    assert "top-secret" not in rendered
    assert "$ scp <tailscale auth key>" in rendered
    assert "$ sudo sh -c" in rendered
    assert _auth_spool("top-secret") not in hosts[0].remote_files


async def test_authenticate_dry_run_never_transfers_key():
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(tailscale.ensure_authenticated, auth_key="top-secret", sudo=True)

    plans, report, hosts = await run(INVENTORY, deploy, dry=True, host_factory=factory)
    assert report is None
    assert plans["node"][0].changed
    assert hosts[0].remote_files == {}


# --- configure_node -----------------------------------------------------------


async def test_exit_node_and_explicit_routes_converge_together():
    host = running_host()

    def deploy(host: Host) -> Generator[OperationRequest]:
        for name in ("Enable exit node", "Enable exit node again"):
            yield op(
                tailscale.configure_node,
                name=name,
                advertise_routes=("192.0.2.0/24",),
                advertise_exit_node=True,
            )

    _plans, report, _ = await run(INVENTORY, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert [entry.changed for entry in report.log] == [True, False]
    assert host.tailscale_prefs["advertise_routes"] == [
        "0.0.0.0/0",
        "192.0.2.0/24",
        "::/0",
    ]


async def test_exit_node_only_apply_models_implicit_routes():
    host = running_host()
    ctx, commands = await materialize(
        host, op(tailscale.configure_node, advertise_exit_node=True)
    )
    await send_command(host, commands[0])
    assert host.tailscale_prefs["advertise_routes"] == [
        "0.0.0.0/0",
        "192.0.2.0/24",
        "198.51.100.0/24",
        "::/0",
    ]
    ctx, commands = await materialize(
        host, op(tailscale.configure_node, advertise_exit_node=True)
    )
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(
        host, op(tailscale.configure_node, advertise_exit_node=False)
    )
    await send_command(host, commands[0])
    assert host.tailscale_prefs["advertise_routes"] == [
        "192.0.2.0/24",
        "198.51.100.0/24",
    ]


async def test_explicit_default_routes_without_exit_node_converge():
    # Default routes advertised explicitly while the exit-node flag is
    # unchanged stay stored: the apply must converge, not churn every run.
    host = running_host()
    request = op(
        tailscale.configure_node, advertise_routes=("0.0.0.0/0", "::/0")
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert commands == [
        TailscaleSetCommand(flags=("--advertise-routes=0.0.0.0/0,::/0",))
    ]
    await send_command(host, commands[0])
    assert host.tailscale_prefs["advertise_routes"] == ["0.0.0.0/0", "::/0"]
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []


def test_set_command_quotes_each_flag():
    cmd = TailscaleSetCommand(flags=("--hostname=node; echo unsafe", "--ssh=true"))
    assert cmd.shell() == "tailscale set '--hostname=node; echo unsafe' --ssh=true"
    assert command_shell(cmd, sudo=True) == f"sudo {cmd.shell()}"


async def test_configure_node_apply_converges_and_preserves_unspecified_flags():
    host = running_host()

    def deploy(host: Host) -> Generator[OperationRequest]:
        for name in ("Configure", "Configure again"):
            yield op(
                tailscale.configure_node,
                name=name,
                advertise_exit_node=True,
                sudo=True,
            )

    plans, report, _ = await run(INVENTORY, deploy, host_factory=lambda entry: host)
    assert all(plan.changed for plan in plans["node"])
    assert report is not None
    first, second = report.log
    assert first.changed and not second.changed
    assert host.elevated_tailscale_prefs["advertise_exit_node"] is True
    assert host.elevated_tailscale_prefs["ssh_enabled"] is True
    assert host.tailscale_prefs["advertise_exit_node"] is False


# --- ensure_connection_state --------------------------------------------------


async def test_connection_state_apply_converges():
    host = running_host()

    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            tailscale.ensure_connection_state, name="Down", present=False, sudo=True
        )
        yield op(
            tailscale.ensure_connection_state,
            name="Down again",
            present=False,
            sudo=True,
        )
        yield op(tailscale.ensure_connection_state, name="Up", present=True, sudo=True)

    _plans, report, _ = await run(INVENTORY, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert [entry.changed for entry in report.log] == [True, False, True]
    assert host.elevated_tailscale_status["backend_state"] == "Running"


# --- configure_ip_forwarding --------------------------------------------------


async def test_forwarding_apply_converges_and_logs_sudo():
    host = SimulatedHost(name="h")

    def deploy(host: Host) -> Generator[OperationRequest]:
        for name in ("Forward", "Forward again"):
            yield op(
                tailscale.configure_ip_forwarding,
                name=name,
                advertise_routes=("192.0.2.0/24",),
                ipv6=False,
                sudo=True,
            )

    _plans, report, _ = await run(INVENTORY, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert [entry.changed for entry in report.log] == [True, False]
    assert host.sysctls == {"net.ipv4.ip_forward": 1}
    assert "$ sudo sysctl -w net.ipv4.ip_forward=1" in format_log(report, show_commands=True)


# --- Unknown kwargs absorption -------------------------------------------------


async def test_operations_absorb_unknown_kwargs():
    sysctls = {"net.ipv4.ip_forward": 1, "net.ipv6.conf.all.forwarding": 1}
    requests = [
        op(tailscale.ensure_authenticated, unknown_option=True),
        op(tailscale.configure_node, unknown_option=True),
        op(tailscale.ensure_connection_state, unknown_option=True),
        op(
            tailscale.configure_ip_forwarding,
            advertise_exit_node=True,
            unknown_option=True,
        ),
    ]
    for request in requests:
        host = running_host(sysctls=sysctls)
        _ctx, commands = await materialize(host, request)
        assert commands == []


# --- Public surface and request validation ------------------------------------


def test_public_exports_match_namespace():
    for name in (
        "TailscaleStatus",
        "TailscaleIPs",
        "TailscalePrefs",
        "TailscalePeerCount",
        "TailscaleStatusInfo",
        "TailscalePrefsInfo",
        "TailscaleAuthUploadCommand",
        "TailscaleAuthenticateCommand",
        "TailscaleConnectionCommand",
        "TailscaleSetCommand",
    ):
        assert getattr(reemote, name) is getattr(tailscale, name)
    for name in (
        "ensure_authenticated",
        "configure_node",
        "ensure_connection_state",
        "configure_ip_forwarding",
    ):
        assert callable(getattr(tailscale, name))
        assert name not in reemote.__all__


def test_operation_sequence_arguments_must_be_tuples():
    with pytest.raises(TypeError, match="unhashable"):
        op(tailscale.configure_node, advertise_routes=["192.0.2.0/24"])
    with pytest.raises(TypeError, match="unhashable"):
        op(
            tailscale.ensure_authenticated,
            auth_key="secret",
            advertise_tags=["tag:one"],
        )


def test_meta_parameters_are_not_forwarded_to_operation():
    request = op(
        tailscale.ensure_authenticated,
        auth_key="secret",
        sudo=Privilege.ON,
        su=Privilege.OFF,
        doas=Privilege.OFF,
    )
    assert request.kwargs == {"auth_key": "secret"}


def test_auth_shell_rendering_keeps_dangerous_spool_literal():
    spool = "/tmp/private dir/key with spaces; echo unsafe"
    cmd = TailscaleAuthenticateCommand(spool=spool)
    rendered = cmd.shell()
    assert shlex.quote(f"--authkey=file:{spool}") in rendered
    assert shlex.quote("/tmp/private dir") in shlex.split(rendered)[2]
