# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Fixture-inexpressible unit tests for the ufw module.

Canned-shell and operation-form coverage (fact parsing, numbered/tuple row
shapes, default policy/logging/state transitions, rule add/delete/insert and
``ValueError`` guards) lives in the native YAML fixture leaves under
``tests/fixtures/modules/ufw/``. This file keeps what the fixture harness does
not model: ``SimulatedHost`` seam copy/mutator semantics and
``firewall_reads_denied``, two-tier ``CommandNotFoundError``/``PrivilegeError``
propagation, ``gather_fact`` fan-out, command-shell ``su`` and legacy
positional dataclass signatures, tuple port normalization, unknown
``**kwargs`` absorption, and end-to-end ``run``/``run_prepare``/``run_apply``
convergence, lockstep and dry-run behaviour.
"""

import shlex
from types import SimpleNamespace
from typing import Any

import pytest

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
    format_log,
    format_plan,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandNotFoundError, Host, PrivilegeError
from reemote.modules import ufw
from reemote.modules.ufw.ufw import (
    UfwApplications,
    UfwDefaultPolicyCommand,
    UfwLoggingCommand,
    UfwResetCommand,
    UfwRule,
    UfwRuleCommand,
    UfwRules,
    UfwStateCommand,
    UfwStatus,
    UfwStatusInfo,
    _parse_tuple_line,
    _rule_key,
    _rule_to_tuple_line,
)
from tests.simulated_host import SimulatedHost

APP_LIST = (
    "Available applications:\n"
    "  Nginx Full\n"
    "  Nginx HTTP\n"
    "  Nginx HTTPS\n"
    "  OpenSSH\n"
)


class CannedShellHost(Host):
    """Answers the transport seam with canned results instead of connecting.

    The probe tier (the bare read and its ``sudo -n`` retry, one shell
    string) answers ``stdout`` with ``exit_status``/``stderr``; a
    ``sudo``-wrapped elevated re-read answers ``elevated_stdout`` when
    one is set (the denied-login fallback shape, the mysql precedent).
    """

    def __init__(
        self,
        stdout: str,
        *,
        exit_status: int = 0,
        stderr: str = "",
        elevated_stdout: str | None = None,
    ):
        super().__init__(name="canned")
        self._stdout = stdout
        self._exit_status = exit_status
        self._stderr = stderr
        self._elevated_stdout = elevated_stdout
        self.shells: list[str] = []

    @property
    def last_shell(self) -> str | None:
        """The most recent shell the fact issued (the old recorder name)."""
        return self.shells[-1] if self.shells else None

    async def _run_shell(self, shell: str) -> Any:
        self.shells.append(shell)
        if shell.startswith("sudo ") and self._elevated_stdout is not None:
            return SimpleNamespace(
                exit_status=0, stdout=self._elevated_stdout, stderr=""
            )
        return SimpleNamespace(
            exit_status=self._exit_status,
            stdout=self._stdout,
            stderr=self._stderr,
        )


def make_ctx(host: Host) -> OpContext:
    """A prepare-phase context over one host, the operation-test pattern."""
    return OpContext(host=host, facts=FactCache(host, phase="prepare"))


def rule_row(**overrides) -> UfwRule:
    """One numbered rule row with every field defaulted, for seam seeding."""
    row: UfwRule = {
        "number": 1,
        "action": "ALLOW",
        "direction": "IN",
        "log": False,
        "v6": False,
        "to_addr": "Anywhere",
        "port": "22",
        "protocol": "tcp",
        "app": "",
        "from_addr": "Anywhere",
        "from_port": "",
        "interface": "",
        "interface_out": "",
        "comment": "",
    }
    row.update(overrides)
    return row


def status_record(**overrides) -> UfwStatusInfo:
    """An active status record with realistic defaults, for seam seeding."""
    record: UfwStatusInfo = {
        "active": True,
        "logging": "low",
        "default_incoming": "deny",
        "default_outgoing": "allow",
        "default_routed": "disabled",
    }
    record.update(overrides)
    return record


async def test_ufw_status_seam_copy():
    """The seam returns a copy -- mutating it never touches simulated state."""
    record = status_record()
    host = SimulatedHost(name="h", ufw_status=record)
    info = await UfwStatus.process(host)
    assert info == record
    info["active"] = False
    assert host.ufw_status["active"] is True


async def test_ufw_rules_seam_copy():
    """The seam copies each entry -- mutating one never touches state."""
    host = SimulatedHost(name="h", ufw_rules=[rule_row()])
    rules = await UfwRules.process(host)
    assert rules == [rule_row()]
    rules[0]["port"] = "9999"
    assert host.ufw_rules[0]["port"] == "22"


def test_rule_to_tuple_line_roundtrips():
    """A rule entry renders back to a tuple line the parser reads equal."""
    line = _rule_to_tuple_line(
        rule_row(port="80,443", from_addr="192.168.0.0/24", comment="http-in")
    )
    assert line == (
        "### tuple ### allow tcp 80,443 0.0.0.0/0 any 192.168.0.0/24 in "
        "comment=687474702d696e"
    )
    parsed = _parse_tuple_line(line, v6=False, number=1)
    assert _rule_key(parsed) == _rule_key(rule_row(number=1, port="80,443", from_addr="192.168.0.0/24", comment="http-in"))

    source_line = _rule_to_tuple_line(
        rule_row(number=1, port="53", protocol="udp", from_port="1024:65535")
    )
    assert source_line == (
        "### tuple ### allow udp 53 0.0.0.0/0 1024:65535 0.0.0.0/0 in"
    )
    assert _rule_key(_parse_tuple_line(source_line, v6=False, number=1)) == _rule_key(
        rule_row(number=1, port="53", protocol="udp", from_port="1024:65535")
    )

    route_line = _rule_to_tuple_line(
        rule_row(
            number=1,
            direction="FWD",
            port="80",
            protocol="tcp",
            interface="eth0",
            interface_out="eth1",
        )
    )
    assert route_line == (
        "### tuple ### route:allow tcp 80 0.0.0.0/0 any 0.0.0.0/0 in_eth0!out_eth1"
    )
    assert _rule_key(_parse_tuple_line(route_line, v6=False, number=1)) == _rule_key(
        rule_row(
            number=1,
            direction="FWD",
            port="80",
            protocol="tcp",
            interface="eth0",
            interface_out="eth1",
        )
    )


async def test_ufw_rules_inactive_seam_no_file_read():
    """A SimulatedHost answers the inactive fallback from its in-memory
    ``ufw_rules`` -- it never issues the unseedable file read."""
    host = SimulatedHost(name="h", ufw_rules=[rule_row(), rule_row(number=2, v6=True)])
    rules = await UfwRules.process(host)
    assert [r["number"] for r in rules] == [1, 2]
    assert not any("### tuple ###" in s for s in host.ran_shells)


async def test_ufw_applications_seam_copy():
    """The seam returns a copy of the name list."""
    host = SimulatedHost(name="h", ufw_applications=["OpenSSH"])
    names = await UfwApplications.process(host)
    assert names == ["OpenSSH"]
    names.append("Nginx Full")
    assert host.ufw_applications == ["OpenSSH"]


async def test_denied_seam_status_read_reloads_elevated_offline():
    """The SimulatedHost seam honours ``firewall_reads_denied``: the
    unprivileged tier answers the denial sentinel, the elevated re-read falls
    back to the in-memory state -- the two-tier contract, offline."""
    host = SimulatedHost(name="h", ufw_status=status_record(active=True))
    host.firewall_reads_denied = True
    info = await UfwStatus.process(host)
    assert info["active"] is True


async def test_denied_seam_rules_read_reloads_elevated_offline():
    """The rules seam runs the same denied-then-elevated dance offline: a
    denied login still ends up with the seeded rules, copied."""
    host = SimulatedHost(name="h", ufw_rules=[rule_row()])
    host.firewall_reads_denied = True
    rules = await UfwRules.process(host)
    assert rules == [rule_row()]
    rules[0]["port"] = "9999"
    assert host.ufw_rules[0]["port"] == "22"


async def test_gather_fact_status_fans_out():
    """The fan-out drives every host's seam read, keyed by host name."""
    host1 = SimulatedHost(name="web1", ufw_status=status_record())
    host2 = SimulatedHost(name="web2")
    result = await gather_fact([host1, host2], UfwStatus)
    assert result["web1"]["active"] is True
    assert result["web2"]["active"] is False


async def test_gather_fact_applications_over_canned_shells():
    """The fan-out drives the real-transport path with the same app-list shell."""
    host1 = CannedShellHost(APP_LIST)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    result = await gather_fact([host1, host2], UfwApplications)
    assert result == {
        "web1": ["Nginx Full", "Nginx HTTP", "Nginx HTTPS", "OpenSSH"],
        "web2": [],
    }
    assert host1.last_shell == UfwApplications.COMMAND


def test_state_command_renders_and_elevates():
    """--force on enable skips the ssh-disruption prompt; disable never
    prompts. sudo prefixes the whole shell, su wraps it."""
    assert UfwStateCommand().shell() == "ufw --force enable"
    assert UfwStateCommand(enabled=False).shell() == "ufw disable"
    assert command_shell(UfwStateCommand(), sudo=True) == "sudo ufw --force enable"
    assert command_shell(UfwStateCommand(), su=True) == (
        f"su -c {shlex.quote('ufw --force enable')}"
    )


def test_rule_command_preserves_legacy_positional_signature():
    """The pre-source-port constructor order still maps every argument."""
    command = UfwRuleCommand(
        "deny",
        "out",
        False,
        "25",
        "tcp",
        "",
        "192.0.2.0/24",
        "198.51.100.10",
        "eth1",
        True,
        "legacy positional rule",
        2,
        True,
    )
    assert command == UfwRuleCommand(
        action="deny",
        direction="out",
        port="25",
        protocol="tcp",
        from_ip="192.0.2.0/24",
        to_ip="198.51.100.10",
        interface="eth1",
        log=True,
        comment="legacy positional rule",
        insert=2,
    )
    assert command.from_port == ""
    assert command.interface_out == ""
    assert command.shell() == (
        "ufw insert 2 deny out on eth1 log proto tcp "
        "from 192.0.2.0/24 to 198.51.100.10 port 25 "
        "comment 'legacy positional rule'"
    )


async def test_rule_logged_add_delete_round_trip():
    """Adding and then deleting a logged limit rule leaves the simulated
    ruleset empty, including the (v6) twin ufw maintains."""
    host = SimulatedHost(name="h")
    add_ctx = make_ctx(host)
    add = [
        c async for c in ufw.rule(
            add_ctx, action="limit", port=2222, protocol="tcp", log=True
        )
    ]
    assert add_ctx.changed
    assert len(add) == 1
    assert add[0].shell() == (
        "ufw limit in log proto tcp from any to any port 2222"
    )
    await send_command(host, add[0])
    assert len(host.ufw_rules) == 2

    delete_ctx = make_ctx(host)
    delete = [
        c async for c in ufw.rule(
            delete_ctx,
            action="limit", port=2222, protocol="tcp", log=True, present=False,
        )
    ]
    assert delete_ctx.changed
    assert delete[0].shell() == (
        "ufw delete limit in log proto tcp from any to any port 2222"
    )
    await send_command(host, delete[0])
    assert host.ufw_rules == []


async def test_state_seam_enable_fills_installation_defaults():
    """The enable arm activates and fills the empty fields with the
    installation defaults a freshly enabled ufw reports."""
    host = SimulatedHost(name="h")
    await send_command(host, UfwStateCommand(enabled=True))
    assert host.ufw_status == status_record()
    await send_command(host, UfwStateCommand(enabled=False))
    assert host.ufw_status["active"] is False
    assert host.ufw_status["default_incoming"] == ""


async def test_state_seam_enable_keeps_seeded_policy():
    """A policy set before enabling survives the enable."""
    host = SimulatedHost(name="h")
    await send_command(host, UfwDefaultPolicyCommand(policy="reject"))
    await send_command(host, UfwStateCommand(enabled=True))
    assert host.ufw_status["default_incoming"] == "reject"
    assert host.ufw_status["default_outgoing"] == "allow"


async def test_default_policy_seam_each_direction():
    host = SimulatedHost(name="h", ufw_status=status_record())
    await send_command(host, UfwDefaultPolicyCommand(policy="reject", direction="routed"))
    assert host.ufw_status["default_routed"] == "reject"
    assert host.ufw_status["default_incoming"] == "deny"


async def test_logging_seam_on_semantics():
    """``on`` reads as low when off and keeps the current level otherwise."""
    host = SimulatedHost(name="h", ufw_status=status_record(logging="off"))
    await send_command(host, UfwLoggingCommand(level="on"))
    assert host.ufw_status["logging"] == "low"
    await send_command(host, UfwLoggingCommand(level="high"))
    assert host.ufw_status["logging"] == "high"
    await send_command(host, UfwLoggingCommand(level="on"))
    assert host.ufw_status["logging"] == "high"


async def test_reset_seam_clears_rules_and_status():
    host = SimulatedHost(
        name="h", ufw_status=status_record(), ufw_rules=[rule_row()]
    )
    await send_command(host, UfwResetCommand())
    assert host.ufw_rules == []
    assert host.ufw_status["active"] is False


async def test_rule_seam_add_then_readd_is_noop():
    """The add lands with its v6 twin; a fresh operation read sees the row
    and plans no change (the per-step cache property)."""
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [c async for c in ufw.rule(ctx, port=22, protocol="tcp")]
    for cmd in commands:
        await send_command(host, cmd)
    assert len(host.ufw_rules) == 2
    assert [r["number"] for r in host.ufw_rules] == [1, 2]
    assert host.ufw_rules[0]["v6"] is False
    assert host.ufw_rules[1]["v6"] is True
    ctx = make_ctx(host)
    commands = [c async for c in ufw.rule(ctx, port=22, protocol="tcp")]
    assert commands == []


async def test_rule_seam_delete_removes_row_and_twin():
    """One delete descriptor removes the v4 row and its v6 twin, and the
    remaining rows renumber."""
    host = SimulatedHost(name="h")
    for port in ("22", "80"):
        await send_command(host, UfwRuleCommand(port=port, protocol="tcp"))
    assert len(host.ufw_rules) == 4
    await send_command(host, UfwRuleCommand(port="22", protocol="tcp", present=False))
    assert [r["port"] for r in host.ufw_rules] == ["80", "80"]
    assert [r["number"] for r in host.ufw_rules] == [1, 2]


async def test_rule_seam_insert_renumbers():
    """An insert at position 1 lands first and renumbers the rest."""
    host = SimulatedHost(name="h")
    await send_command(host, UfwRuleCommand(port="22", protocol="tcp"))
    await send_command(
        host, UfwRuleCommand(action="deny", port="23", protocol="tcp", insert=1)
    )
    assert host.ufw_rules[0]["port"] == "23"
    assert host.ufw_rules[0]["action"] == "DENY"
    assert [r["number"] for r in host.ufw_rules] == [1, 2, 3, 4]


async def test_rule_seam_v6_specific_add_is_single_row():
    """An IPv6-addressed rule adds no v4 twin."""
    host = SimulatedHost(name="h")
    await send_command(
        host, UfwRuleCommand(port="22", protocol="tcp", from_ip="2001:db8::/32")
    )
    assert len(host.ufw_rules) == 1
    assert host.ufw_rules[0]["v6"] is True
    assert host.ufw_rules[0]["from_addr"] == "2001:db8::/32"


async def test_rule_seam_duplicates_all_deleted():
    """The operation yields one delete per duplicate; sending them all
    clears every matching row and twin."""
    host = SimulatedHost(name="h")
    await send_command(host, UfwRuleCommand(port="22", protocol="tcp"))
    await send_command(host, UfwRuleCommand(port="22", protocol="tcp"))
    assert len(host.ufw_rules) == 4
    ctx = make_ctx(host)
    commands = [c async for c in ufw.rule(ctx, port=22, protocol="tcp", present=False)]
    assert len(commands) == 2
    for cmd in commands:
        await send_command(host, cmd)
    assert host.ufw_rules == []


async def test_rule_seam_source_port_roundtrip():
    """The simulator stores and matches source ports through add/re-add/delete."""
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        c async for c in ufw.rule(ctx, port=53, from_port=1024, protocol="udp")
    ]
    for cmd in commands:
        await send_command(host, cmd)
    assert len(host.ufw_rules) == 2
    assert {row["from_port"] for row in host.ufw_rules} == {"1024"}

    ctx = make_ctx(host)
    assert [c async for c in ufw.rule(ctx, port=53, from_port=1024, protocol="udp")] == []

    ctx = make_ctx(host)
    commands = [
        c async for c in ufw.rule(
            ctx, port=53, from_port=1024, protocol="udp", present=False
        )
    ]
    assert len(commands) == 1
    for cmd in commands:
        await send_command(host, cmd)
    assert host.ufw_rules == []


async def test_rule_seam_route_interfaces_roundtrip():
    """The simulator preserves both routed interfaces and deletes only the
    matching input/output pair."""
    host = SimulatedHost(name="h")
    cmd = UfwRuleCommand(
        port="80", protocol="tcp", route=True,
        interface="eth0", interface_out="eth1",
    )
    await send_command(host, cmd)
    assert len(host.ufw_rules) == 2
    assert {(row["interface"], row["interface_out"]) for row in host.ufw_rules} == {
        ("eth0", "eth1")
    }

    ctx = make_ctx(host)
    assert [
        c async for c in ufw.rule(
            ctx, port=80, protocol="tcp", route=True,
            interface_in="eth0", interface_out="eth1",
        )
    ] == []

    await send_command(
        host,
        UfwRuleCommand(
            port="80", protocol="tcp", route=True,
            interface="eth0", interface_out="eth2", present=False,
        ),
    )
    assert len(host.ufw_rules) == 2
    await send_command(
        host,
        UfwRuleCommand(
            port="80", protocol="tcp", route=True,
            interface="eth0", interface_out="eth1", present=False,
        ),
    )
    assert host.ufw_rules == []


async def test_ufw_baseline_end_to_end():
    """The documented baseline: enable, deny incoming, allow SSH, allow the
    web multiport from a subnet. The plan shows every step changed (the
    prepare cache persists); the apply log shows the default policy no-op
    once the enable step has run; a second prepare no-ops everything."""

    def baseline_deploy(host):
        yield op(ufw.state, name="Enable ufw", enabled=True, sudo=True)
        yield op(
            ufw.default_policy,
            name="Deny incoming",
            direction="incoming",
            policy="deny",
            sudo=True,
        )
        yield op(
            ufw.rule,
            name="Allow SSH",
            port=22,
            protocol="tcp",
            comment="Allow SSH",
            sudo=True,
        )
        yield op(
            ufw.rule,
            name="Allow web from the LAN",
            port=(80, 443),
            protocol="tcp",
            from_ip="192.168.1.0/24",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], baseline_deploy)
    assert [p.changed for p in plans["h"]] == [True, True, True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in report.log] == [True, False, True, True]
    log = format_log(report, show_commands=True)
    assert "$ sudo ufw --force enable" in log
    assert (
        "$ sudo ufw allow in proto tcp from any to any port 22 comment 'Allow SSH'"
        in log
    )
    assert (
        "$ sudo ufw allow in proto tcp from 192.168.1.0/24 to any port 80,443" in log
    )
    assert host.ufw_status["active"] is True
    assert len(host.ufw_rules) == 4
    _runtimes, plans2 = await run_prepare([host], baseline_deploy)
    assert [p.changed for p in plans2["h"]] == [False, False, False, False]
    assert plans2["h"][0].reason == "ufw is already active"
    assert plans2["h"][1].reason == "ufw default incoming policy is already deny"
    assert plans2["h"][2].reason == "ufw rule exists"
    assert plans2["h"][3].reason == "ufw rule exists"


async def test_rule_delete_end_to_end():
    """A stored commented rule deletes through the driver (comment-less
    delete ignores the comment); a second prepare reads it gone."""

    def cleanup_deploy(host):
        yield op(
            ufw.rule,
            name="Drop the SSH rule",
            port=22,
            protocol="tcp",
            present=False,
            sudo=True,
        )

    host = SimulatedHost(
        name="h",
        ufw_rules=[rule_row(comment="Allow SSH"), rule_row(number=2, v6=True)],
    )
    runtimes, plans = await run_prepare([host], cleanup_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert "$ sudo ufw delete allow in proto tcp from any to any port 22" in (
        format_log(report, show_commands=True)
    )
    assert host.ufw_rules == []
    _runtimes, plans2 = await run_prepare([host], cleanup_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "ufw rule does not exist"


async def test_rule_source_port_and_route_interfaces_end_to_end():
    """Both new rule forms converge through prepare/apply and then no-op."""

    def advanced_deploy(host):
        yield op(
            ufw.rule,
            name="Allow DNS replies from client ports",
            port=53,
            from_port=1024,
            protocol="udp",
            sudo=True,
        )
        yield op(
            ufw.rule,
            name="Forward HTTP from LAN to DMZ",
            port=80,
            protocol="tcp",
            route=True,
            interface_in="eth0",
            interface_out="eth1",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], advanced_deploy)
    assert [plan.changed for plan in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in report.log] == [True, True]
    log = format_log(report, show_commands=True)
    assert (
        "$ sudo ufw allow in proto udp from any port 1024 to any port 53" in log
    )
    assert (
        "$ sudo ufw route allow in on eth0 out on eth1 proto tcp "
        "from any to any port 80" in log
    )
    assert len(host.ufw_rules) == 4
    _runtimes, plans2 = await run_prepare([host], advanced_deploy)
    assert [plan.changed for plan in plans2["h"]] == [False, False]
    assert [plan.reason for plan in plans2["h"]] == [
        "ufw rule exists",
        "ufw rule exists",
    ]


async def test_reset_end_to_end_stays_stateless():
    """The reset applies and clears the seam; a second prepare STILL plans
    it (the operation maps to no persistent state)."""

    def reset_deploy(host):
        yield op(ufw.reset, name="Reset ufw", sudo=True)

    host = SimulatedHost(
        name="h", ufw_status=status_record(), ufw_rules=[rule_row()]
    )
    runtimes, plans = await run_prepare([host], reset_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert "$ sudo ufw --force reset" in format_log(report, show_commands=True)
    assert host.ufw_rules == []
    assert host.ufw_status["active"] is False
    _runtimes, plans2 = await run_prepare([host], reset_deploy)
    assert plans2["h"][0].changed


async def test_two_host_lockstep_enable():
    """Across two hosts the driver pairs the Nth request: both firewalls
    enable in the same step."""

    def enable_deploy(host):
        yield op(ufw.state, name="Enable ufw", enabled=True, sudo=True)

    hosts = [SimulatedHost(name="web1"), SimulatedHost(name="web2")]
    runtimes, plans = await run_prepare(hosts, enable_deploy)
    assert plans["web1"][0].changed
    assert plans["web2"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert len(report.log) == 2
    assert all(entry.changed for entry in report.log)
    for host in hosts:
        assert host.ufw_status["active"] is True


async def test_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the change is planned (and renders
    in format_plan) but nothing runs, so the seam stays untouched."""

    def ssh_deploy(host):
        yield op(
            ufw.rule,
            name="Allow SSH",
            port=22,
            protocol="tcp",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        ssh_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (UfwRuleCommand(port="22", protocol="tcp"),)
    assert "Allow SSH" in format_plan(plans)
    assert host.ufw_rules == []


@pytest.mark.parametrize("fact_cls", [UfwStatus, UfwRules, UfwApplications])
async def test_missing_ufw_raises_command_not_found(fact_cls):
    """A missing ``ufw`` raises ``CommandNotFoundError`` on every root-read fact
    rather than reading an inactive/empty default."""
    host = CannedShellHost("", exit_status=1, stderr="sh: 1: ufw: not found")
    with pytest.raises(CommandNotFoundError):
        await fact_cls.process(host)


@pytest.mark.parametrize("fact_cls", [UfwStatus, UfwRules, UfwApplications])
async def test_elevated_refusal_propagates(fact_cls):
    """A refusal on both tiers fails loud with ``PrivilegeError``."""
    host = CannedShellHost("", exit_status=1, stderr="sudo: a password is required")
    with pytest.raises(PrivilegeError):
        await fact_cls.process(host)


async def test_denied_seam_applications_read_reloads_elevated_offline():
    """The applications seam also answers ``firewall_reads_denied`` on tier 1 only."""
    host = SimulatedHost(name="h", ufw_applications=["OpenSSH"])
    host.firewall_reads_denied = True
    assert await UfwApplications.process(host) == ["OpenSSH"]


def test_ufw_files_command_orders_both_package_roots():
    """The stored-rules listing names /etc/ufw before /var/lib/ufw, each v4 first."""
    listing = UfwRules.FILES_COMMAND
    paths = (
        "/etc/ufw/user.rules",
        "/etc/ufw/user6.rules",
        "/var/lib/ufw/user.rules",
        "/var/lib/ufw/user6.rules",
    )
    assert [listing.index(path) for path in paths] == sorted(
        listing.index(path) for path in paths
    )


async def test_operations_absorb_unknown_kwargs():
    """Unknown keywords are absorbed by ``**kwargs`` on every operation."""
    for call in (
        lambda ctx: ufw.state(ctx, some_global="ignored"),
        lambda ctx: ufw.default_policy(ctx, some_global="ignored"),
        lambda ctx: ufw.logging(ctx, some_global="ignored"),
        lambda ctx: ufw.reset(ctx, some_global="ignored"),
        lambda ctx: ufw.rule(ctx, port=22, protocol="tcp", some_global="ignored"),
    ):
        ctx = make_ctx(SimulatedHost(name="h"))
        commands = [c async for c in call(ctx)]
        assert len(commands) == 1


async def test_rule_tuple_ports_normalize_to_multiport():
    """Tuple ports render as one comma multiport (YAML lists stay lists in the
    fixture harness, so tuple normalization is pinned here)."""
    host = SimulatedHost(name="h", ufw_rules=[rule_row(port="80,443")])
    ctx = make_ctx(host)
    assert [c async for c in ufw.rule(ctx, port=(80, 443), protocol="tcp")] == []

    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        c
        async for c in ufw.rule(
            ctx, port=53, from_port=(1024, 2048), protocol="udp"
        )
    ]
    assert commands == [
        UfwRuleCommand(port="53", from_port="1024,2048", protocol="udp")
    ]
