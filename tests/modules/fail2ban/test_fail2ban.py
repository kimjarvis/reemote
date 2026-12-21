# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for fail2ban facts, operations and command descriptors."""

import re
import shlex
from collections.abc import Generator
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest

import reemote
from reemote import Host, OperationRequest, fail2ban, format_log, op
from reemote.core import FactCache, OpContext
from reemote.drivers import command_shell, gather_fact, run, send_command
from reemote.hosts import CommandNotFoundError, HostConnectionError
from reemote.modules.fail2ban.fail2ban import (
    Fail2banBannedIps,
    Fail2banJails,
    Fail2banJailStatus,
    Fail2banReloadCommand,
    Fail2banSetCommand,
)
from tests.simulated_host import SimulatedHost

STATUS = """Status
|- Number of jail: 2
`- Jail list:\tsshd, apache-auth
"""
JAIL_STATUS = """Status for the jail: sshd
|- Filter
|  |- Currently failed: 1
|  |- Total failed: 3
|  |- File list:
|  |- Ignore list:
|  |- Ignore count: 0
|  |- Find time: 600
|  |- Bantime: 3600
|  |- Date: Wed Dec 02 10:00:00 2026
|  `- Banned IP list:\t192.0.2.1 2001:db8::1
`- Actions
   |- Currently banned: 2
   |- Total banned: 5
   |- Banned IP list:\t192.0.2.1 2001:db8::1
"""
STATUS_INFO = {
    "currently_failed": 1,
    "total_failed": 3,
    "currently_banned": 2,
    "total_banned": 5,
    "banned_ips": ["192.0.2.1", "2001:db8::1"],
}
INVENTORY = [
    {
        "host": "node",
        "family": "Ubuntu",
        "connection": {"key_path": "~/.ssh/id_ed25519"},
    }
]


class CannedHost(Host):
    """Answer fail2ban-client reads with canned stdout and exit status."""

    def __init__(self, stdout: str = "", exit_status: int = 0):
        super().__init__(name="canned")
        self.stdout = stdout
        self.exit_status = exit_status
        self.shells: list[str] = []
        self.privileged: list[tuple[str, dict[str, bool]]] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        if self.exit_status == 127:
            raise CommandNotFoundError(self.name, shell, 127, "not found")
        return self.stdout

    async def run_shell_privileged_result(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> SimpleNamespace:
        self.privileged.append((shell, {"sudo": sudo, "su": su, "doas": doas}))
        return SimpleNamespace(
            stdout=self.stdout, stderr="not found" if self.exit_status == 127 else "",
            exit_status=self.exit_status,
        )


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


# --- Facts -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fact", "kwargs", "output", "expected", "command"),
    [
        (Fail2banJails, {}, STATUS, ["sshd", "apache-auth"], "fail2ban-client status"),
        (
            Fail2banBannedIps,
            {"jail": "sshd"},
            "192.0.2.1 2001:db8::1\n192.0.2.2\n",
            ["192.0.2.1", "2001:db8::1", "192.0.2.2"],
            "fail2ban-client get sshd banip",
        ),
        (
            Fail2banJailStatus,
            {"jail": "sshd"},
            JAIL_STATUS,
            STATUS_INFO,
            "fail2ban-client status sshd",
        ),
    ],
)
async def test_facts_parse_real_transport(fact, kwargs, output, expected, command):
    host = CannedHost(output)
    assert await fact.process(host, **kwargs) == expected
    assert host.shells == [command]


@pytest.mark.parametrize(
    ("fact", "kwargs", "expected"),
    [
        (Fail2banJails, {}, []),
        (Fail2banBannedIps, {"jail": "sshd"}, []),
        (Fail2banJailStatus, {"jail": "sshd"}, Fail2banJailStatus.empty()),
    ],
)
@pytest.mark.parametrize("output", ["", "  \n"])
def test_facts_have_total_parsers(fact, kwargs, expected, output):
    assert fact.parse([output]) == expected


def test_jail_list_parser_handles_blank_and_unprefixed_rows():
    assert Fail2banJails.parse(["Jail list: sshd, , apache-auth,"]) == [
        "sshd",
        "apache-auth",
    ]
    assert Fail2banJails.parse(["Status", "`- Jail list:   "]) == []


def test_jail_status_parser_defaults_missing_counters():
    parsed = Fail2banJailStatus.parse(["`- Banned IP list:"])
    assert parsed == {
        "currently_failed": 0,
        "total_failed": 0,
        "currently_banned": 0,
        "total_banned": 0,
        "banned_ips": [],
    }


@pytest.mark.parametrize(
    ("fact", "seam", "value", "kwargs"),
    [
        (Fail2banJails, "fail2ban_jails", ["sshd"], {}),
        (
            Fail2banBannedIps,
            "fail2ban_banned_ips",
            {"sshd": ["192.0.2.1"]},
            {"jail": "sshd"},
        ),
        (
            Fail2banJailStatus,
            "fail2ban_jail_status",
            {"sshd": STATUS_INFO},
            {"jail": "sshd"},
        ),
    ],
)
async def test_seam_reads_are_copies(fact, seam, value, kwargs):
    host = SimulatedHost(name="h", **{seam: value})
    result = await fact.process(host, **kwargs)
    assert result == (value if fact is Fail2banJails else value["sshd"])
    if isinstance(result, dict):
        result["banned_ips"].append("changed")
    else:
        result.append("changed")
    assert getattr(host, seam) == value


async def test_unknown_simulated_jail_uses_fact_default():
    host = SimulatedHost(name="h")
    assert await Fail2banBannedIps.process(host, "missing") == []
    assert await Fail2banJailStatus.process(host, "missing") == Fail2banJailStatus.empty()


@pytest.mark.parametrize(
    ("fact", "kwargs", "expected", "command"),
    [
        (Fail2banJails, {}, ["root-jail"], "fail2ban-client status"),
        (
            Fail2banBannedIps,
            {"jail": "sshd"},
            ["192.0.2.1"],
            "fail2ban-client get sshd banip",
        ),
        (
            Fail2banJailStatus,
            {"jail": "sshd"},
            STATUS_INFO,
            "fail2ban-client status sshd",
        ),
    ],
)
@pytest.mark.parametrize(
    ("flags", "method"),
    [({"sudo": True}, "sudo"), ({"su": True}, "su"), ({"doas": True}, "doas")],
)
async def test_elevated_fact_transport_forwards_flags(
    fact, kwargs, expected, command, flags, method
):
    output = {
        "Fail2banJails": STATUS.replace("sshd, apache-auth", "root-jail"),
        "Fail2banBannedIps": "192.0.2.1\n",
        "Fail2banJailStatus": JAIL_STATUS,
    }[fact.__name__]
    host = CannedHost(output)
    assert await fact.process(host, **kwargs, **flags) == expected
    assert host.shells == []
    expected_flags = {"sudo": False, "su": False, "doas": False}
    expected_flags.update(flags)
    assert host.privileged == [(command, expected_flags)]
    assert flags[method] is True


async def test_elevated_seams_are_separate_from_login_identity():
    host = SimulatedHost(name="h")
    host.fail2ban_banned_ips["sshd"] = ["192.0.2.1"]
    host.elevated_fail2ban_banned_ips["sshd"] = []
    assert await Fail2banBannedIps.process(host, "sshd") == ["192.0.2.1"]
    assert await Fail2banBannedIps.process(host, "sshd", sudo=True) == []


async def test_fact_commands_quote_jail_names():
    jail = "sshd; echo unsafe"
    assert Fail2banBannedIps.command(jail) == f"fail2ban-client get {shlex.quote(jail)} banip"
    assert Fail2banJailStatus.command(jail) == f"fail2ban-client status {shlex.quote(jail)}"


async def test_missing_command_raises_for_both_transport_tiers():
    for flags in ({}, {"sudo": True}):
        with pytest.raises(CommandNotFoundError, match="command not found"):
            await Fail2banJails.process(CannedHost("", 127), **flags)


@pytest.mark.parametrize(
    "error", [CommandNotFoundError("fail2ban-client", 127, "", "not found"), HostConnectionError([])]
)
async def test_fact_transport_errors_propagate(error):
    class BrokenHost(Host):
        async def run_shell(self, shell: str) -> str:
            raise error

    with pytest.raises(type(error), match=re.escape(str(error))):
        await Fail2banJails.process(BrokenHost(name="broken"))


async def test_fact_gather_preserves_host_order():
    hosts = [CannedHost(STATUS), CannedHost("Status\n`- Jail list:")]
    hosts[1].name = "second"
    assert await gather_fact(hosts, Fail2banJails) == {
        "canned": ["sshd", "apache-auth"],
        "second": [],
    }


# --- Descriptors -------------------------------------------------------------


def test_descriptors_are_frozen_hashable_and_quoted():
    commands = [
        Fail2banSetCommand(jail="sshd; echo unsafe", action="banip", ip="192.0.2.1; echo unsafe"),
        Fail2banReloadCommand(jail="apache auth"),
    ]
    assert len(set(commands)) == 2
    with pytest.raises(FrozenInstanceError):
        commands[0].jail = "other"
    assert commands[0].shell() == (
        f"fail2ban-client set {shlex.quote('sshd; echo unsafe')} banip "
        f"{shlex.quote('192.0.2.1; echo unsafe')}"
    )
    assert commands[1].shell() == "fail2ban-client reload 'apache auth'"
    assert Fail2banReloadCommand().shell() == "fail2ban-client reload"
    assert command_shell(commands[0], sudo=True) == f"sudo {commands[0].shell()}"


# --- Operations --------------------------------------------------------------


@pytest.mark.parametrize(
    ("operation", "banned", "action", "changed"),
    [
        ("ensure_ip_banned", [], "banip", True),
        ("ensure_ip_banned", ["192.0.2.1"], None, False),
        ("ensure_ip_unbanned", ["192.0.2.1"], "unbanip", True),
        ("ensure_ip_unbanned", [], None, False),
    ],
)
async def test_ban_operations_are_idempotent(operation, banned, action, changed):
    host = SimulatedHost(name="h", fail2ban_banned_ips={"sshd": list(banned)})
    request = op(fail2ban.ensure_ip_banned if operation == "ensure_ip_banned" else fail2ban.ensure_ip_unbanned, jail="sshd", ip="192.0.2.1", ignored_global=True)
    ctx, commands = await materialize(host, request)
    assert ctx.changed is changed
    assert commands == ([] if action is None else [Fail2banSetCommand("sshd", action, "192.0.2.1")])
    assert ctx.reason


async def test_ban_operations_converge_and_update_status():
    host = SimulatedHost.from_inventory(INVENTORY[0])

    def deploy(host: Host) -> Generator[OperationRequest]:
        for name in ("Ban", "Ban again", "Unban", "Unban again"):
            operation = fail2ban.ensure_ip_unbanned if name.startswith("Unban") else fail2ban.ensure_ip_banned
            yield op(operation, name=name, jail="sshd", ip="192.0.2.1", sudo=True)

    plans, report, _ = await run(INVENTORY, deploy, host_factory=lambda entry: host)
    assert [plan.changed for plan in plans["node"]] == [True, True, False, False]
    assert report is not None
    assert [entry.changed for entry in report.log] == [True, False, True, False]
    assert host.elevated_fail2ban_banned_ips["sshd"] == []
    assert host.elevated_fail2ban_jail_status["sshd"]["currently_banned"] == 0
    assert host.elevated_fail2ban_jail_status["sshd"]["total_banned"] == 1
    assert host.fail2ban_banned_ips == {}
    assert "$ sudo fail2ban-client set sshd banip 192.0.2.1" in format_log(report, show_commands=True)


async def test_elevated_operation_reads_root_store_not_login_store():
    host = SimulatedHost(name="h", fail2ban_banned_ips={"sshd": ["192.0.2.1"]})
    ctx, commands = await materialize(host, op(fail2ban.ensure_ip_banned, jail="sshd", ip="192.0.2.1", sudo=True))
    assert ctx.changed
    assert commands == [Fail2banSetCommand("sshd", "banip", "192.0.2.1")]
    await send_command(host, commands[0], sudo=True)
    assert host.elevated_fail2ban_banned_ips["sshd"] == ["192.0.2.1"]
    assert host.fail2ban_banned_ips["sshd"] == ["192.0.2.1"]


@pytest.mark.parametrize("jail", [None, "sshd", "apache auth"])
async def test_reload_is_stateless_and_always_yields(jail):
    ctx, commands = await materialize(SimulatedHost(name="h"), op(fail2ban.reload_config, jail=jail, sudo=True))
    assert ctx.changed
    assert commands == [Fail2banReloadCommand(jail)]
    assert "Reloading fail2ban" in ctx.reason
    if jail:
        assert jail in ctx.reason


async def test_reload_apply_logs_scoped_sudo_command():
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(fail2ban.reload_config, name="Reload sshd", jail="sshd", sudo=True)

    _plans, report, _ = await run(INVENTORY, deploy, host_factory=SimulatedHost.from_inventory)
    assert report is not None
    assert "$ sudo fail2ban-client reload sshd" in format_log(report, show_commands=True)


async def test_dry_run_never_mutates_state():
    host = SimulatedHost.from_inventory(INVENTORY[0])

    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(fail2ban.ensure_ip_banned, jail="sshd", ip="192.0.2.1")

    plans, report, _ = await run(INVENTORY, deploy, dry=True, host_factory=lambda entry: host)
    assert plans["node"][0].changed
    assert report is None
    assert host.fail2ban_banned_ips == {}


# --- Public surface ----------------------------------------------------------


def test_public_exports_match_namespace():
    for name in (
        "Fail2banBannedIps",
        "Fail2banJailStatus",
        "Fail2banJailStatusInfo",
        "Fail2banJails",
        "Fail2banReloadCommand",
        "Fail2banSetCommand",
    ):
        assert getattr(reemote, name) is getattr(reemote.fail2ban, name)
    for name in ("ensure_ip_banned", "ensure_ip_unbanned", "reload_config"):
        assert callable(getattr(reemote.fail2ban, name))
        assert name not in reemote.__all__


def test_meta_parameters_are_not_forwarded_to_operation():
    request = op(fail2ban.ensure_ip_banned, jail="sshd", ip="192.0.2.1", sudo=True, name="Ban")
    assert request.kwargs == {"jail": "sshd", "ip": "192.0.2.1"}
