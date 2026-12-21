# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for the Tailscale facts, operations and command descriptors."""

import asyncio
import json
import os
import re
import runpy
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
from reemote.core import FactCache, OpContext, OperationError
from reemote.drivers import command_shell, gather_fact, run, send_command
from reemote.hosts import CommandNotFoundError, HostConnectionError
from reemote.modules.sysctl.sysctl import SysctlSetCommand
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
PREFS = json.dumps(
    {
        "AdvertiseRoutes": ["192.0.2.0/24", "192.0.2.0/24", "198.51.100.0/24"],
        "AdvertiseExitNode": False,
        "AcceptRoutes": True,
        "AcceptDNS": True,
        "ShieldsUp": False,
        "RunSSH": True,
        "WantRunning": True,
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
# The connection-state example's preflight gate lives in the script itself;
# ``runpy`` reads it the way a reader runs it -- by path -- and import opens no
# connection.
EXAMPLES_TAILSCALE = Path(__file__).resolve().parents[3] / "examples/modules/tailscale"
CONNECTION_STATE_EXAMPLE = EXAMPLES_TAILSCALE / "tailscale_ensure_connection_state.py"
TWO_HOSTS_INVENTORY = [
    {"host": "node", "family": "Ubuntu", "connection": {}},
    {"host": "peer", "family": "Ubuntu", "connection": {}},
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


# --- Facts: real transport and parsing ----------------------------------------


@pytest.mark.parametrize(
    ("fact", "expected"),
    [
        (TailscaleStatus, STATUS_INFO),
        (TailscaleIPs, STATUS_INFO["tailscale_ips"]),
        (TailscalePeerCount, 2),
    ],
)
async def test_status_facts_parse_real_transport(fact, expected):
    host = CannedHost()
    assert await fact.process(host) == expected
    assert host.shells == ["tailscale status --json"]


async def test_prefs_parse_real_transport():
    host = CannedHost(PREFS)
    assert await TailscalePrefs.process(host) == PREFS_INFO
    assert host.shells == ["tailscale debug prefs --json"]


@pytest.mark.parametrize(
    ("fact", "expected"),
    [
        (
            TailscaleStatus,
            {
                "backend_state": "Unknown",
                "self_dns_name": "",
                "tailscale_ips": [],
                "current_tailnet": "",
                "online": False,
            },
        ),
        (TailscaleIPs, []),
        (TailscalePeerCount, 0),
        (
            TailscalePrefs,
            {
                "advertise_routes": [],
                "advertise_exit_node": False,
                "accept_routes": False,
                "accept_dns": False,
                "shields_up": False,
                "ssh_enabled": False,
                "want_running": False,
            },
        ),
    ],
)
@pytest.mark.parametrize("output", ["", "not json", "null", "[]", "42"])
def test_facts_have_total_parsers(fact, expected, output):
    assert fact.parse([output]) == expected


def test_facts_reject_wrong_json_field_types():
    output = [
        json.dumps(
            {
                "BackendState": 7,
                "Self": {
                    "DNSName": None,
                    "TailscaleIPs": "100.64.0.1",
                    "Online": "false",
                },
                "CurrentTailnet": [],
                "Peer": [],
            }
        )
    ]
    assert TailscaleStatus.parse(output) == {
        "backend_state": "Unknown",
        "self_dns_name": "",
        "tailscale_ips": [],
        "current_tailnet": "",
        "online": False,
    }
    assert TailscaleIPs.parse(output) == []
    assert TailscalePeerCount.parse(output) == 0
    assert TailscalePrefs.parse(["null"])["ssh_enabled"] is False
    assert (
        TailscalePrefs.parse([json.dumps({"RunSSH": "true"})])["ssh_enabled"] is False
    )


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


@pytest.mark.parametrize(
    ("flags", "method"),
    [({"sudo": True}, "sudo"), ({"su": True}, "su"), ({"doas": True}, "doas")],
)
async def test_elevated_fact_transport_forwards_flags(flags, method):
    host = CannedHost()
    assert await TailscaleStatus.process(host, **flags) == STATUS_INFO
    assert host.shells == []
    expected_flags = {"sudo": False, "su": False, "doas": False}
    expected_flags.update(flags)
    assert host.privileged == [("tailscale status --json", expected_flags)]
    assert flags[method] is True


async def test_elevated_seams_are_separate_from_login_identity():
    host = SimulatedHost(name="h")
    host.tailscale_status["backend_state"] = "Running"
    host.elevated_tailscale_status["backend_state"] = "Stopped"
    assert (await TailscaleStatus.process(host))["backend_state"] == "Running"
    assert (await TailscaleStatus.process(host, sudo=True))[
        "backend_state"
    ] == "Stopped"


async def test_elevated_read_keeps_stdout_on_nonzero_exit():
    # The CLI exits non-zero when tailscaled is unreachable, and older
    # releases exited 1 for a logged-out node even after printing the JSON,
    # so an elevated read must report the state instead of raising.
    needs_login = json.dumps({"BackendState": "NeedsLogin", "Self": {"Online": False}})
    host = CannedHost(needs_login, exit_status=1)
    status = await TailscaleStatus.process(host, sudo=True)
    assert status["backend_state"] == "NeedsLogin"
    assert host.shells == []


async def test_elevated_read_maps_missing_command_to_not_found():
    host = CannedHost("", exit_status=127)
    with pytest.raises(CommandNotFoundError, match="command not found"):
        await TailscalePrefs.process(host, sudo=True)
    assert host.privileged == [
        ("tailscale debug prefs --json", {"sudo": True, "su": False, "doas": False})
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


async def test_elevated_read_does_not_blame_tailscale_for_a_missing_sudo():
    # A host that ships no sudo is an escalation problem, not proof that the
    # CLI is absent: only the wrapper's own diagnostic is present, so the read
    # stays on the tolerant tier instead of raising CommandNotFoundError.
    host = CannedHost("", exit_status=1, stderr="sudo: command not found")
    status = await TailscaleStatus.process(host, sudo=True)
    assert status["backend_state"] == "Unknown"


async def test_real_transport_preserves_json_line_separators():
    # A raw U+2028 is legal inside a JSON string value; pre-splitting with
    # ``splitlines`` would break the document apart, so it must reach the
    # parser as one item.
    stdout = json.dumps(
        {"BackendState": "Running", "Self": {"DNSName": "node\u2028.example"}},
        ensure_ascii=False,
    )
    status = await TailscaleStatus.process(CannedHost(stdout))
    assert status["self_dns_name"] == "node\u2028.example"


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


async def test_authenticate_running_is_noop_even_without_key():
    ctx, commands = await materialize(
        running_host(), op(tailscale.ensure_authenticated)
    )
    assert commands == []
    assert not ctx.changed
    assert ctx.reason == "Tailscale is already authenticated and running"


@pytest.mark.parametrize("state", ["Stopped", "NeedsLogin", "Unknown"])
async def test_authenticate_requires_key_when_not_running(state):
    host = SimulatedHost(name="h")
    host.tailscale_status["backend_state"] = state
    with pytest.raises(OperationError, match="provide auth_key"):
        await materialize(host, op(tailscale.ensure_authenticated))


async def test_authenticate_yields_upload_then_cleanup_command():
    ctx, commands = await materialize(
        SimulatedHost(name="h"),
        op(
            tailscale.ensure_authenticated,
            auth_key="top-secret",
            hostname="node",
            login_server="https://login.example.ts.net",
            advertise_tags=("tag:one",),
            sudo=True,
            ignored_global=True,
        ),
    )
    assert ctx.changed
    assert commands == [
        TailscaleAuthUploadCommand(
            auth_key="top-secret", dest=_auth_spool("top-secret")
        ),
        TailscaleAuthenticateCommand(
            spool=_auth_spool("top-secret"),
            hostname="node",
            login_server="https://login.example.ts.net",
            advertise_tags=("tag:one",),
        ),
    ]
    assert "top-secret" not in ctx.reason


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


async def test_configure_node_reconciles_only_changed_flags():
    host = running_host()
    host.tailscale_prefs["advertise_routes"] = []
    ctx, commands = await materialize(
        host,
        op(
            tailscale.configure_node,
            advertise_routes=("198.51.100.0/24", "192.0.2.0/24"),
            advertise_exit_node=True,
            accept_routes=True,
            accept_dns=False,
            shields_up=False,
            ssh=False,
        ),
    )
    assert ctx.changed
    assert commands == [
        TailscaleSetCommand(
            flags=(
                "--advertise-routes=0.0.0.0/0,192.0.2.0/24,198.51.100.0/24,::/0",
                "--advertise-exit-node=true",
                "--accept-dns=false",
                "--ssh=false",
            )
        )
    ]
    assert "advertise_exit_node" in ctx.reason


async def test_configure_node_ignores_route_order_and_duplicates():
    host = running_host()
    host.tailscale_prefs["advertise_routes"] = ["192.0.2.0/24"]
    ctx, commands = await materialize(
        host,
        op(tailscale.configure_node, advertise_routes=("192.0.2.0/24", "192.0.2.0/24")),
    )
    assert not ctx.changed and commands == []


async def test_configure_node_exit_node_compares_effective_default_routes():
    host = running_host()
    host.tailscale_prefs.update(
        advertise_exit_node=True,
        advertise_routes=["0.0.0.0/0", "::/0", "192.0.2.0/24"],
    )
    ctx, commands = await materialize(
        host,
        op(
            tailscale.configure_node,
            advertise_routes=("192.0.2.0/24",),
            advertise_exit_node=True,
        ),
    )
    assert not ctx.changed and commands == []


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


async def test_configure_node_empty_routes_clear_existing_routes():
    host = running_host()
    ctx, commands = await materialize(
        host, op(tailscale.configure_node, advertise_routes=())
    )
    assert commands == [TailscaleSetCommand(flags=("--advertise-routes=",))]
    assert ctx.changed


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


async def test_configure_node_none_leaves_every_preference_alone():
    ctx, commands = await materialize(running_host(), op(tailscale.configure_node))
    assert commands == []
    assert not ctx.changed


@pytest.mark.parametrize("state", ["Stopped", "NeedsLogin"])
async def test_configure_node_requires_running_node(state):
    host = SimulatedHost(name="h")
    host.tailscale_status["backend_state"] = state
    with pytest.raises(OperationError, match="authenticate the node"):
        await materialize(host, op(tailscale.configure_node, ssh=True))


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


@pytest.mark.parametrize(
    ("state", "present", "action", "changed"),
    [
        ("Running", True, None, False),
        ("Stopped", False, None, False),
        ("Stopped", True, "up", True),
        ("NeedsLogin", True, "up", True),
        ("Running", False, "down", True),
        ("NeedsLogin", False, None, False),
    ],
)
async def test_connection_state_idempotence(state, present, action, changed):
    host = SimulatedHost(name="h")
    host.tailscale_status["backend_state"] = state
    ctx, commands = await materialize(
        host, op(tailscale.ensure_connection_state, present=present)
    )
    assert ctx.changed is changed
    assert commands == ([] if action is None else [TailscaleConnectionCommand(action)])
    if action:
        await send_command(host, commands[0])
        assert (host.tailscale_status["backend_state"] == "Running") is (action == "up")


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


# --- example: the connection-state preflight gate -----------------------------


def loaded_globals(entrypoint) -> dict:
    """The globals a ``runpy``-loaded script's function actually reads.

    ``runpy.run_path`` returns a *snapshot* of the module namespace, so
    patching that dict leaves the functions reading their own globals; the
    corpus' example tests (see ``wireguard_config.py``) go through the
    entrypoint instead, which is what this helper returns.
    """
    return entrypoint.__globals__


async def test_preflight_refuses_a_node_that_never_enrolled(monkeypatch):
    """A logged-out node stops the example before ``tailscale up`` can block.

    Finding 15 of the #125 sweep: on a ``NeedsLogin`` node the CLI prints a
    login URL and waits for a browser, so the row waited out its whole budget
    instead of naming the absent enrolment. The gate is what turns that stall
    back into an attributable, sub-second failure, so the test pins the three
    things a reader needs from it: the state it reads, the hosts it names, and
    the script it points at.
    """
    program = runpy.run_path(str(CONNECTION_STATE_EXAMPLE))
    gathered: list[list[str]] = []

    async def fake_gather(hosts, fact, *args, **kwargs):
        assert fact is tailscale.TailscaleStatus
        gathered.append([host.name for host in hosts])
        return {
            "node": {"backend_state": "NeedsLogin"},
            "peer": {"backend_state": "Running"},
        }

    monkeypatch.setitem(
        loaded_globals(program["refuse_interactive_login"]), "gather_fact", fake_gather
    )
    with pytest.raises(SystemExit) as refusal:
        await program["refuse_interactive_login"](TWO_HOSTS_INVENTORY)

    assert gathered == [["node", "peer"]]
    message = str(refusal.value)
    assert "NeedsLogin" in message
    assert "node" in message
    assert "peer" not in message
    assert "tailscale_ensure_authenticated.py" in message


@pytest.mark.parametrize("state", ["Running", "Stopped", "Unknown"])
async def test_preflight_passes_a_node_that_can_reconnect(monkeypatch, state):
    """Only the interactive-login state is refused, and the gate returns quietly."""
    program = runpy.run_path(str(CONNECTION_STATE_EXAMPLE))

    async def fake_gather(hosts, fact, *args, **kwargs):
        return {host.name: {"backend_state": state} for host in hosts}

    monkeypatch.setitem(
        loaded_globals(program["refuse_interactive_login"]), "gather_fact", fake_gather
    )
    assert await program["refuse_interactive_login"](INVENTORY) == {"node": state}


async def test_main_awaits_the_gate_before_the_plan(monkeypatch, tmp_path):
    """The gate runs after inventory validation and before any dry plan."""
    program = runpy.run_path(str(CONNECTION_STATE_EXAMPLE))
    inventory_file = tmp_path / "inventory.json"
    inventory_file.write_text(json.dumps(TWO_HOSTS_INVENTORY), encoding="utf-8")

    async def fake_gather(hosts, fact, *args, **kwargs):
        assert fact is tailscale.TailscaleStatus
        return {
            "node": {"backend_state": "NeedsLogin"},
            "peer": {"backend_state": "Running"},
        }

    async def never_run(*args, **kwargs):
        raise AssertionError("the plan must not run once the gate refuses")

    namespace = loaded_globals(program["main"])
    monkeypatch.setitem(namespace, "gather_fact", fake_gather)
    monkeypatch.setitem(namespace, "run", never_run)
    with pytest.raises(SystemExit) as refusal:
        await program["main"](["--inventory", str(inventory_file), "--check"])

    message = str(refusal.value)
    assert "NeedsLogin" in message
    assert "node" in message
    assert "peer" not in message
    assert "tailscale_ensure_authenticated.py" in message


async def test_main_check_stops_after_the_plan(monkeypatch, tmp_path):
    """``--check`` gathers the gate and dry plan, then returns without applying."""
    program = runpy.run_path(str(CONNECTION_STATE_EXAMPLE))
    inventory_file = tmp_path / "inventory.json"
    inventory_file.write_text(json.dumps(INVENTORY), encoding="utf-8")
    calls: list[bool] = []

    async def fake_gather(hosts, fact, *args, **kwargs):
        return {host.name: {"backend_state": "Running"} for host in hosts}

    async def fake_run(inventory, deploy, *, dry=False, **kwargs):
        calls.append(dry)
        assert dry is True
        return {"node": []}, None, []

    namespace = loaded_globals(program["main"])
    monkeypatch.setitem(namespace, "gather_fact", fake_gather)
    monkeypatch.setitem(namespace, "run", fake_run)
    assert await program["main"](["--inventory", str(inventory_file), "--check"]) is None
    assert calls == [True]


# --- configure_ip_forwarding --------------------------------------------------


async def test_forwarding_not_needed_is_noop_without_fact_read():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(tailscale.configure_ip_forwarding))
    assert not ctx.changed and commands == []
    assert "not needed" in ctx.reason


@pytest.mark.parametrize(
    ("live", "ipv6", "expected"),
    [
        ({}, True, ["net.ipv4.ip_forward", "net.ipv6.conf.all.forwarding"]),
        ({"net.ipv4.ip_forward": 1}, True, ["net.ipv6.conf.all.forwarding"]),
        ({"net.ipv4.ip_forward": 1, "net.ipv6.conf.all.forwarding": 1}, True, []),
        ({"net.ipv4.ip_forward": 1}, False, []),
    ],
)
async def test_forwarding_reconciles_only_disabled_values(live, ipv6, expected):
    host = SimulatedHost(name="h", sysctls=live)
    ctx, commands = await materialize(
        host,
        op(tailscale.configure_ip_forwarding, advertise_exit_node=True, ipv6=ipv6),
    )
    assert commands == [SysctlSetCommand(key=key, value="1") for key in expected]
    assert ctx.changed is bool(expected)
    if not expected:
        assert "already enabled" in ctx.reason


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
