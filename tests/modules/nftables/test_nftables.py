# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for nftables JSON facts and targeted operations."""

import json
import os
import shlex
import subprocess
from types import SimpleNamespace

import pytest

from reemote import (
    NftablesChainCommand,
    NftablesChains,
    NftablesElementsCommand,
    NftablesRuleCommand,
    NftablesRules,
    NftablesRuleset,
    NftablesRulesetCommand,
    NftablesSetCommand,
    NftablesSets,
    NftablesTableCommand,
    NftablesTables,
    nftables,
)
from reemote.core import FactCache, OpContext
from reemote.drivers import command_shell, send_command
from reemote.hosts import CommandNotFoundError, Host, PrivilegeError
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    def __init__(
        self,
        stdout: str = "",
        *,
        exit_status: int = 0,
        stderr: str = "",
        elevated_stdout: str | None = None,
    ):
        super().__init__(name="canned")
        self.stdout = stdout
        self.exit_status = exit_status
        self.stderr = stderr
        self.elevated_stdout = elevated_stdout
        self.shells: list[str] = []

    async def _run_shell(self, shell: str):
        self.shells.append(shell)
        if shell.startswith("sudo ") and self.elevated_stdout is not None:
            return SimpleNamespace(
                exit_status=0, stdout=self.elevated_stdout, stderr=""
            )
        return SimpleNamespace(
            exit_status=self.exit_status, stdout=self.stdout, stderr=self.stderr
        )


RULESET_JSON = json.dumps(
    {
        "nftables": [
            {"metainfo": {"version": "1.0.9"}},
            {"table": {"family": "inet", "name": "filter", "handle": 1}},
            {
                "chain": {
                    "family": "inet",
                    "table": "filter",
                    "name": "input",
                    "type": "filter",
                    "hook": "input",
                    "prio": 0,
                    "policy": "accept",
                    "handle": 2,
                }
            },
            {
                "set": {
                    "family": "inet",
                    "table": "filter",
                    "name": "trusted",
                    "type": "ipv4_addr",
                    "flags": ["interval"],
                    "timeout": "5m",
                    "elem": ["10.0.0.0/8", "192.0.2.1"],
                    "handle": 3,
                }
            },
            {
                "map": {
                    "family": "inet",
                    "table": "filter",
                    "name": "ports",
                    "type": "inet_service",
                    "map": True,
                    "handle": 4,
                }
            },
            {
                "rule": {
                    "family": "inet",
                    "table": "filter",
                    "chain": "input",
                    "comment": "reemote:ssh",
                    "expr": [
                        {
                            "match": {
                                "op": "==",
                                "left": {"payload": {"protocol": "tcp", "field": "dport"}},
                                "right": 22,
                            }
                        },
                        {"accept": None},
                    ],
                    "handle": 5,
                }
            },
        ]
    }
)


def make_ctx(host: Host) -> OpContext:
    return OpContext(host=host, facts=FactCache(host, phase="prepare"))


def shell_inner(shell: str) -> str:
    parts = shlex.split(shell)
    assert parts[:2] == ["sh", "-c"]
    return parts[2]


def run_fake_nft(shell: str, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    capture = tmp_path / "nft.capture"
    script = bin_dir / "nft"
    script.write_text(
        "#!/bin/sh\n"
        f"printf 'CALL\\n' >> {shlex.quote(str(capture))}\n"
        f"printf 'ARG:%s\\n' \"$@\" >> {shlex.quote(str(capture))}\n"
        f"cat >> {shlex.quote(str(capture))}\n"
    )
    script.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")
    result = subprocess.run(
        ["bash", "-c", shell], capture_output=True, text=True, env=env, check=False
    )
    return result, capture.read_text()


def seeded_host() -> SimulatedHost:
    return SimulatedHost(name="h", nftables_ruleset=NftablesRuleset.parse([RULESET_JSON]))


def test_ruleset_normalizes_every_resource_kind():
    result = NftablesRuleset.parse(RULESET_JSON.splitlines())
    assert result["tables"][("inet", "filter")]["handle"] == 1
    assert result["chains"][("inet", "filter", "input")]["priority"] == 0
    assert result["sets"][("inet", "filter", "trusted")]["elements"] == [
        "10.0.0.0/8",
        "192.0.2.1",
    ]
    assert result["maps"][("inet", "filter", "ports")]["set_type"] == "inet_service"
    assert result["rules"][0]["handle"] == 5


async def test_hoisted_rule_comment_is_matched_and_idempotent():
    """Real ``nft -j`` output carries the comment on the rule, not in ``expr``.

    Matching only the expr-level shape makes every run re-add the rule, so the
    demo chain accumulates duplicates instead of converging.
    """
    host = seeded_host()
    rules = await NftablesRules.process(host)
    assert rules[0]["comment"] == "reemote:ssh"
    assert all("comment" not in expression for expression in rules[0]["expr"])
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.rule(
            ctx, "input", "filter", "tcp dport 22 accept", comment="reemote:ssh"
        )
    ] == []
    assert not ctx.changed
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.rule(
            ctx, "input", "filter", "tcp dport 22 accept", comment="other:tag"
        )
    ]
    assert len(commands) == 1 and commands[0].action == "add"
    assert shell_inner(commands[0].shell()).count("delete rule") == 0


@pytest.mark.parametrize("empty", ["", "   ", '{"nftables": []}'])
def test_ruleset_empty_output_is_real_empty_state(empty):
    assert NftablesRuleset.parse([empty]) == {
        "tables": {},
        "chains": {},
        "sets": {},
        "maps": {},
        "rules": [],
    }


def test_ruleset_rejects_invalid_json_and_non_object():
    with pytest.raises(ValueError):
        NftablesRuleset.parse(["not json"])
    with pytest.raises(TypeError):
        NftablesRuleset.parse(["[]"])


async def test_facts_real_transport_and_filters():
    host = CannedShellHost(RULESET_JSON)
    assert (await NftablesTables.process(host))[("inet", "filter")]["handle"] == 1
    assert await NftablesTables.process(host, "ip") == {}
    assert (await NftablesChains.process(host, "inet", "filter"))[(
        "inet", "filter", "input"
    )]["policy"] == "accept"
    assert (await NftablesSets.process(host))[("inet", "filter", "trusted")]["flags"] == [
        "interval"
    ]
    assert (await NftablesSets.process(host))[("inet", "filter", "ports")]["set_type"] == (
        "inet_service"
    )
    assert len(await NftablesRules.process(host, chain="input")) == 1
    assert await NftablesRules.process(host, chain="output") == []
    assert set(host.shells) == {NftablesRuleset.COMMAND}


async def test_denied_read_reloads_elevated_and_seam_copies():
    host = CannedShellHost(
        "", exit_status=1, stderr="sudo: a password is required", elevated_stdout=RULESET_JSON
    )
    assert (await NftablesTables.process(host))[("inet", "filter")]["handle"] == 1
    assert host.shells[-1] == "sudo nft -j list ruleset"
    simulated = seeded_host()
    simulated.firewall_reads_denied = True
    result = await NftablesSets.process(simulated)
    result[("inet", "filter", "trusted")]["elements"].append("bad")
    assert "bad" not in simulated.nftables_ruleset["sets"][
        ("inet", "filter", "trusted")
    ]["elements"]


async def test_missing_binary_and_elevated_refusal_fail_loud():
    with pytest.raises(CommandNotFoundError):
        await NftablesRuleset.process(
            CannedShellHost("", exit_status=1, stderr="nft: command not found")
        )
    with pytest.raises(PrivilegeError):
        await NftablesRuleset.process(
            CannedShellHost("", exit_status=1, stderr="sudo: a password is required")
        )


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (NftablesTableCommand(table="filter"), "nft add table inet filter"),
        (NftablesTableCommand(table="filter", present=False), "nft delete table inet filter"),
        (
            NftablesChainCommand(table="filter", name="input"),
            "nft add chain inet filter input",
        ),
        (
            NftablesSetCommand(table="filter", name="trusted"),
            "nft add set inet filter trusted",
        ),
        (
            NftablesRuleCommand(table="filter", chain="input", action="delete", handle=9),
            "nft delete rule inet filter input handle 9",
        ),
    ],
)
def test_descriptor_shells(command, expected):
    assert command.shell() == expected


def test_descriptor_quotes_names_and_elevates():
    command = NftablesTableCommand(table="a;b")
    assert command.shell() == "nft add table inet 'a;b'"
    assert command_shell(command, sudo=True) == "sudo nft add table inet 'a;b'"


async def test_table_create_noop_remove():
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [command async for command in nftables.table(ctx, "filter")]
    assert ctx.changed and len(commands) == 1
    await send_command(host, commands[0])
    assert (await NftablesTables.process(host))[("inet", "filter")]["name"] == "filter"
    ctx = make_ctx(host)
    assert [command async for command in nftables.table(ctx, "filter")] == []
    assert not ctx.changed
    ctx = make_ctx(host)
    commands = [command async for command in nftables.table(ctx, "filter", present=False)]
    await send_command(host, commands[0])
    assert await NftablesTables.process(host) == {}


async def test_chain_create_reconcile_and_remove():
    host = seeded_host()
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.chain(
            ctx, "input", "filter", chain_type="filter", hook="input", priority=10
        )
    ]
    assert len(commands) == 1 and ctx.changed
    assert commands[0].action == "replace"
    await send_command(host, commands[0])
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.chain(
            ctx, "input", "filter", chain_type="filter", hook="input", priority=10
        )
    ] == []
    assert not ctx.changed


async def test_chain_policy_update_preserves_rules():
    host = seeded_host()
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.chain(
            ctx, "input", "filter", chain_type="filter", hook="input",
            priority="filter", policy="drop",
        )
    ]
    assert len(commands) == 1 and ctx.changed
    assert commands[0].action == "policy"
    assert "chain inet filter input { policy drop; }" in shell_inner(commands[0].shell())
    await send_command(host, commands[0])
    assert len(await NftablesRules.process(host)) == 1
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.chain(
            ctx, "input", "filter", chain_type="filter", hook="input",
            priority="filter", policy="drop",
        )
    ] == []


async def test_chain_validation_before_fact_read():
    host = CannedShellHost()
    ctx = make_ctx(host)
    with pytest.raises(ValueError, match="supplied together"):
        [command async for command in nftables.chain(ctx, "input", "filter", hook="input")]
    with pytest.raises(ValueError, match="policy"):
        [command async for command in nftables.chain(ctx, "input", "filter", policy="drop; id")]
    assert host.shells == []


async def test_set_definition_and_element_reconciliation():
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.set(ctx, "trusted", "filter", flags=("interval",))
    ]
    await send_command(host, commands[0])
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.set_elements(
            ctx, "trusted", "filter", ("10.0.0.0/8", "192.0.2.1")
        )
    ]
    assert len(commands) == 1 and ctx.changed
    await send_command(host, commands[0])
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.set_elements(
            ctx, "trusted", "filter", ("10.0.0.0/8", "192.0.2.1"), exclusive=True
        )
    ] == []
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.set_elements(
            ctx, "trusted", "filter", ("192.0.2.1",), exclusive=True
        )
    ]
    assert commands[0].delete == ("10.0.0.0/8",)
    await send_command(host, commands[0])
    assert (await NftablesSets.process(host))[("inet", "filter", "trusted")][
        "elements"
    ] == ["192.0.2.1"]


async def test_rule_comment_identity_update_and_handle_removal():
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.rule(
            ctx, "input", "filter", "tcp dport 22 accept", comment="reemote:ssh"
        )
    ]
    await send_command(host, commands[0])
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.rule(
            ctx, "input", "filter", "tcp dport 22 accept", comment="reemote:ssh"
        )
    ] == []
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.rule(
            ctx, "input", "filter", "tcp dport 443 accept", comment="reemote:ssh"
        )
    ]
    assert len(commands) == 1
    assert commands[0].action == "replace"
    inner = shell_inner(commands[0].shell())
    assert "delete rule inet filter input handle 1" in inner
    assert 'add rule inet filter input tcp dport 443 accept comment "reemote:ssh"' in inner
    await send_command(host, commands[0])
    assert len(await NftablesRules.process(host)) == 1
    current = (await NftablesRules.process(host))[0]
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.rule(
            ctx, "input", "filter", "unused", comment="reemote:ssh", present=False,
            handle=current["handle"],
        )
    ]
    assert commands[0].handle == current["handle"]
    await send_command(host, commands[0])
    assert await NftablesRules.process(host) == []


async def test_rule_exact_match_without_comment_and_insert():
    host = seeded_host()
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.rule(ctx, "input", "filter", "tcp dport 22 accept comment reemote:ssh")
    ] == []
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.rule(
            ctx, "input", "filter", "ip saddr 192.0.2.1 drop", position="insert"
        )
    ]
    assert "insert rule inet filter input ip saddr 192.0.2.1 drop" in shell_inner(
        commands[0].shell()
    )


def test_ruleset_commands_validate_inline_and_host_path():
    inline = NftablesRulesetCommand(ruleset="table inet filter {}", flush=True)
    assert shell_inner(inline.shell()) == (
        "printf '%s\\n' 'flush ruleset\ntable inet filter {}' | nft -c -f -"
    )
    assert shell_inner(NftablesRulesetCommand(ruleset="", validate=False).shell()) == (
        "printf '%s\\n' '' | nft -f -"
    )
    assert NftablesRulesetCommand(src="/etc/nftables.conf", validate=True).shell() == (
        "nft -c -f /etc/nftables.conf"
    )
    flushed = NftablesRulesetCommand(src="/etc/nftables.conf", flush=True)
    assert shell_inner(flushed.shell()) == (
        "{ printf '%s\\n' 'flush ruleset'; cat /etc/nftables.conf; } | nft -c -f -"
    )


async def test_ruleset_operation_yields_fixed_validation_then_apply():
    ctx = make_ctx(SimulatedHost(name="h"))
    commands = [command async for command in nftables.ruleset(ctx, ruleset="")]
    assert len(commands) == 2 and ctx.changed
    assert "-c -f -" in shell_inner(commands[0].shell())
    assert shell_inner(commands[1].shell()).endswith("| nft -f -")
    ctx = make_ctx(SimulatedHost(name="h"))
    assert len([command async for command in nftables.ruleset(ctx, src="/tmp/rules")]) == 2
    with pytest.raises(ValueError, match="exactly one"):
        [command async for command in nftables.ruleset(ctx)]


def test_chain_definition_is_one_valid_privilege_wrapped_transaction(tmp_path):
    command = NftablesChainCommand(
        table="filter",
        name="input",
        definition=" { type filter hook input priority 0; policy accept; }",
    )
    result, capture = run_fake_nft(command.shell(), tmp_path)
    assert result.returncode == 0, result.stderr
    assert capture.count("CALL\n") == 1
    assert "add chain inet filter input { type filter hook input priority 0; policy accept; }" in capture
    assert command_shell(command, sudo=True).startswith("sudo sh -c ")
    assert command_shell(command, doas=True).startswith("doas -n sh -c ")


async def test_generated_chain_block_reaches_nft_intact(tmp_path):
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.chain(
            ctx,
            "input",
            "filter",
            chain_type="filter",
            hook="input",
            priority=0,
            policy="accept",
        )
    ]
    assert len(commands) == 1
    result, capture = run_fake_nft(commands[0].shell(), tmp_path)
    assert result.returncode == 0, result.stderr
    assert capture.count("CALL\n") == 1
    assert (
        "add chain inet filter input { type filter hook input priority 0;"
        " policy accept; }" in capture
    )


async def test_generated_set_block_is_semicolon_terminated(tmp_path):
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.set(
            ctx,
            "trusted",
            "filter",
            set_type="ipv4_addr",
            flags=("interval",),
            timeout="10s",
        )
    ]
    assert len(commands) == 1
    result, capture = run_fake_nft(commands[0].shell(), tmp_path)
    assert result.returncode == 0, result.stderr
    assert capture.count("CALL\n") == 1
    assert (
        "add set inet filter trusted"
        " { type ipv4_addr; flags interval; timeout 10s; }\n" in capture
    )
    assert command_shell(commands[0], sudo=True).startswith("sudo sh -c ")


async def test_rule_comment_reaches_nft_as_a_double_quoted_string(tmp_path):
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    comment = 'reemote: it\'s "ok"'
    commands = [
        command
        async for command in nftables.rule(
            ctx, "input", "filter", "tcp dport 22 accept", comment=comment
        )
    ]
    assert len(commands) == 1
    result, capture = run_fake_nft(commands[0].shell(), tmp_path)
    assert result.returncode == 0, result.stderr
    assert capture.count("CALL\n") == 1
    assert 'comment "reemote: it\'s \\"ok\\""\n' in capture
    await send_command(host, commands[0])
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.rule(
            ctx, "input", "filter", "tcp dport 22 accept", comment=comment
        )
    ] == []


def test_ruleset_pipelines_are_one_privilege_wrapped_transaction(tmp_path):
    inline = NftablesRulesetCommand(ruleset="table inet filter {}", flush=True)
    result, capture = run_fake_nft(inline.shell(), tmp_path / "inline")
    assert result.returncode == 0, result.stderr
    assert capture.count("CALL\n") == 1
    assert "flush ruleset\ntable inet filter {}\n" in capture
    assert command_shell(inline, sudo=True).startswith("sudo sh -c ")

    source = tmp_path / "rules.nft"
    source.write_text("table inet filter {}\n")
    flushed = NftablesRulesetCommand(src=str(source), flush=True)
    result, capture = run_fake_nft(flushed.shell(), tmp_path / "src")
    assert result.returncode == 0, result.stderr
    assert capture.count("CALL\n") == 1
    assert "flush ruleset\ntable inet filter {}\n" in capture
    assert command_shell(flushed, sudo=True).startswith("sudo sh -c ")


def test_elements_add_and_delete_are_one_atomic_transaction(tmp_path):
    command = NftablesElementsCommand(
        table="filter",
        name="trusted",
        add=("192.0.2.1 timeout 1m",),
        delete=("192.0.2.2",),
    )
    result, capture = run_fake_nft(command.shell(), tmp_path)
    assert result.returncode == 0, result.stderr
    assert capture.count("CALL\n") == 1
    assert "add element inet filter trusted { 192.0.2.1 timeout 1m }" in capture
    assert "delete element inet filter trusted { 192.0.2.2 }" in capture
    assert command_shell(command, sudo=True).startswith("sudo sh -c ")


async def test_rule_replacement_preserves_insert_position():
    host = seeded_host()
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.rule(
            ctx,
            "input",
            "filter",
            "tcp dport 443 accept",
            comment="reemote:ssh",
            position="insert",
        )
    ]
    assert len(commands) == 1 and commands[0].action == "replace"
    assert commands[0].insert
    assert 'insert rule inet filter input tcp dport 443 accept comment "reemote:ssh"' in shell_inner(
        commands[0].shell()
    )


async def test_set_definition_change_is_one_atomic_replacement():
    host = seeded_host()
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.set(ctx, "trusted", "filter", set_type="ipv6_addr")
    ]
    assert len(commands) == 1 and commands[0].action == "replace"
    inner = shell_inner(commands[0].shell())
    assert "delete set inet filter trusted" in inner
    assert "add set inet filter trusted { type ipv6_addr; }" in inner
    await send_command(host, commands[0])
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.set(ctx, "trusted", "filter", set_type="ipv6_addr")
    ] == []


@pytest.mark.parametrize(
    ("expression", "requested"),
    [
        ({"counter": {"packets": 9, "bytes": 1024}}, "counter accept"),
        ({"counter": {"packets": 9, "bytes": 1024}}, "counter packets 1 bytes 2 accept"),
        (
            {"limit": {"rate": 10, "rate_unit": "packets", "per": "second"}},
            "limit rate 10/second accept",
        ),
        (
            {"limit": {"rate": 10, "rate_unit": "packets", "per": "second"}},
            "limit rate 10 packets/second accept",
        ),
    ],
)
async def test_mutable_and_limit_rules_are_idempotent(expression, requested):
    state = {
        "tables": {},
        "chains": {},
        "sets": {},
        "maps": {},
        "rules": [
            {
                "family": "inet",
                "table": "filter",
                "chain": "input",
                "expr": [expression, {"accept": None}],
                "handle": 7,
            }
        ],
    }
    host = SimulatedHost(name="h", nftables_ruleset=state)
    ctx = make_ctx(host)
    assert [
        command async for command in nftables.rule(ctx, "input", "filter", requested)
    ] == []
    assert not ctx.changed


async def test_structured_set_elements_round_trip_and_delete_canonically(tmp_path):
    element = {"val": "192.0.2.1", "timeout": 60, "expires": 30, "comment": "foo bar"}
    parsed = NftablesRuleset.parse(
        [
            json.dumps(
                {
                    "nftables": [
                        {
                            "set": {
                                "family": "inet",
                                "table": "filter",
                                "name": "trusted",
                                "type": "ipv4_addr",
                                "elem": [element],
                            }
                        }
                    ]
                }
            )
        ]
    )
    canonical = '192.0.2.1 timeout 60s comment "foo bar"'
    assert parsed["sets"][("inet", "filter", "trusted")]["elements"] == [canonical]

    host = SimulatedHost(name="h", nftables_ruleset=parsed)
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.set_elements(
            ctx, "trusted", "filter", ('192.0.2.1 timeout 1m comment "foo bar"',)
        )
    ] == []
    assert not ctx.changed

    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.set_elements(
            ctx, "trusted", "filter", (), exclusive=True
        )
    ]
    assert commands[0].delete == (canonical,)
    result, capture = run_fake_nft(commands[0].shell(), tmp_path)
    assert result.returncode == 0, result.stderr
    assert f"delete element inet filter trusted {{ {canonical} }}\n" in capture


def _interval_set_dump(elements):
    return json.dumps(
        {
            "nftables": [
                {
                    "set": {
                        "family": "inet",
                        "table": "filter",
                        "name": "trusted",
                        "type": "ipv4_addr",
                        "flags": ["interval"],
                        "elem": list(elements),
                    }
                }
            ]
        }
    )


async def test_prefix_elements_round_trip_as_nft_syntax(tmp_path):
    parsed = NftablesRuleset.parse(
        [
            _interval_set_dump(
                (
                    {"prefix": {"addr": "10.0.0.0", "len": 8}},
                    {"prefix": {"addr": "192.0.2.0", "len": 24}},
                )
            )
        ]
    )
    assert parsed["sets"][("inet", "filter", "trusted")]["elements"] == [
        "10.0.0.0/8",
        "192.0.2.0/24",
    ]

    host = SimulatedHost(name="h", nftables_ruleset=parsed)
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.set_elements(
            ctx, "trusted", "filter", ("10.0.0.0/8", "192.0.2.0/24"), exclusive=True
        )
    ] == []
    assert not ctx.changed

    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.set_elements(
            ctx, "trusted", "filter", ("198.51.100.0/24",), exclusive=True
        )
    ]
    assert len(commands) == 1
    result, capture = run_fake_nft(commands[0].shell(), tmp_path)
    assert result.returncode == 0, result.stderr
    assert "delete element inet filter trusted { 10.0.0.0/8, 192.0.2.0/24 }\n" in capture
    assert '{"prefix"' not in capture


async def test_chain_without_current_priority_is_recreated_without_crashing():
    state = {
        "tables": {},
        "chains": {
            ("inet", "filter", "input"): {
                "family": "inet",
                "table": "filter",
                "name": "input",
                "type": "filter",
                "hook": "input",
                "policy": "accept",
                "handle": 2,
            }
        },
        "sets": {},
        "maps": {},
        "rules": [],
    }
    host = SimulatedHost(name="h", nftables_ruleset=state)
    ctx = make_ctx(host)
    commands = [
        command
        async for command in nftables.chain(
            ctx,
            "input",
            "filter",
            chain_type="filter",
            hook="input",
            priority=0,
            policy="accept",
        )
    ]
    assert len(commands) == 1 and commands[0].action == "replace"
    await send_command(host, commands[0])
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.chain(
            ctx,
            "input",
            "filter",
            chain_type="filter",
            hook="input",
            priority=0,
            policy="accept",
        )
    ] == []


# Expression lists captured from ``nft -j list table inet ...`` on nft 1.0.9, each
# beside one of the rule texts that produces it. The kernel's spelling is what the
# next run has to recognise: an echoed ``in`` operator, a restated default burst,
# an unrendered ``log`` statement or a comma spacing difference all read as a
# missing rule, so the chain grows by one duplicate per run instead of converging.
LIVE_RULE_SHAPES = (
    (
        [
            {"match": {"op": "in", "left": {"ct": {"key": "state"}}, "right": "established"}},
            {"accept": None},
        ],
        "ct state established accept",
    ),
    (
        [
            {
                "match": {
                    "op": "in",
                    "left": {"ct": {"key": "state"}},
                    "right": ["established", "related"],
                }
            },
            {"accept": None},
        ],
        "ct state established,related accept",
    ),
    (
        [
            {
                "match": {
                    "op": "==",
                    "left": {"ct": {"key": "state"}},
                    "right": {"set": ["established", "related"]},
                }
            },
            {"accept": None},
        ],
        "ct state { established,related } accept",
    ),
    (
        [
            {"match": {"op": "in", "left": {"ct": {"key": "state"}}, "right": "invalid"}},
            {"counter": {"packets": 0, "bytes": 0}},
            {"drop": None},
        ],
        "ct state invalid counter drop",
    ),
    (
        [{"match": {"op": "==", "left": {"meta": {"key": "iifname"}}, "right": "lo"}}, {"accept": None}],
        'iifname "lo" accept',
    ),
    (
        [{"match": {"op": "==", "left": {"meta": {"key": "l4proto"}}, "right": "icmp"}}, {"accept": None}],
        "meta l4proto icmp accept",
    ),
    (
        [
            {
                "match": {
                    "op": "==",
                    "left": {"payload": {"protocol": "icmp", "field": "type"}},
                    "right": "echo-request",
                }
            },
            {"limit": {"rate": 5, "burst": 5, "per": "second"}},
            {"accept": None},
        ],
        "icmp type echo-request limit rate 5/second accept",
    ),
    (
        [{"limit": {"rate": 5, "burst": 5, "per": "second"}}, {"accept": None}],
        "limit rate 5/second burst 5 packets accept",
    ),
    # Read back on nft 1.0.9: the burst is always stated, and it defaults to five
    # packets rather than to the rate, so ``limit rate 11/second`` comes back with
    # ``burst 5 packets`` and a burst equal to the rate is a deliberate choice.
    (
        [{"limit": {"rate": 11, "burst": 5, "per": "second"}}, {"accept": None}],
        "limit rate 11/second accept",
    ),
    (
        [{"limit": {"rate": 10, "burst": 10, "per": "second"}}, {"accept": None}],
        "limit rate 10/second burst 10 packets accept",
    ),
    # ``over`` is printed before the rate and a byte rate keeps its unit.
    (
        [
            {"limit": {"rate": 5, "burst": 5, "per": "second", "inv": True}},
            {"drop": None},
        ],
        "limit rate over 5/second drop",
    ),
    (
        [
            {
                "limit": {
                    "rate": 1024,
                    "burst": 5,
                    "per": "second",
                    "rate_unit": "bytes",
                }
            },
            {"accept": None},
        ],
        "limit rate 1024 bytes/second accept",
    ),
    # The rate-limited log statement the article's logging example writes.
    (
        [
            {"limit": {"rate": 5, "burst": 10, "per": "minute"}},
            {"log": {"prefix": "reemote-lab: "}},
            {"counter": {"packets": 3, "bytes": 120}},
            {"drop": None},
        ],
        'limit rate 5/minute burst 10 packets log prefix "reemote-lab: " counter drop',
    ),
    (
        [{"log": {"prefix": "reemote-drop: "}}, {"drop": None}],
        'log prefix "reemote-drop: " drop',
    ),
    # Read back on nft 1.0.9: a log statement that was given the default level or
    # the default group does not mention them again, so spelling them out is not a
    # change the deploy should chase.
    (
        [
            {"log": {"prefix": "reemote-probe: "}},
            {"counter": {"packets": 7, "bytes": 796}},
            {"accept": None},
        ],
        'log prefix "reemote-probe: " level warn counter accept',
    ),
    (
        [
            {"log": {"prefix": "grp: "}},
            {"counter": {"packets": 3, "bytes": 120}},
            {"accept": None},
        ],
        'log prefix "grp: " group 0 counter accept',
    ),
    (
        [
            {"log": {"prefix": "reemote-drop: ", "level": "warn"}},
            {"counter": {"packets": 0, "bytes": 0}},
            {"drop": None},
        ],
        'log prefix "reemote-drop: " level warn counter drop',
    ),
    (
        [
            {
                "match": {
                    "op": "==",
                    "left": {"payload": {"protocol": "ip", "field": "saddr"}},
                    "right": "@badguys",
                }
            },
            {"counter": {"packets": 0, "bytes": 0}},
            {"drop": None},
        ],
        "ip saddr @badguys counter drop",
    ),
)


def live_host(expressions: list[dict], comment: str | None = None) -> SimulatedHost:
    rule = {
        "family": "inet",
        "table": "filter",
        "chain": "input",
        "expr": expressions,
        "handle": 11,
    }
    if comment is not None:
        rule["comment"] = comment
    return SimulatedHost(
        name="h",
        nftables_ruleset={
            "tables": {},
            "chains": {},
            "sets": {},
            "maps": {},
            "rules": [rule],
        },
    )


@pytest.mark.parametrize(("expressions", "text"), LIVE_RULE_SHAPES)
async def test_live_json_shape_converges(expressions, text):
    host = live_host(expressions)
    ctx = make_ctx(host)
    assert [
        command async for command in nftables.rule(ctx, "input", "filter", text)
    ] == []
    assert not ctx.changed


@pytest.mark.parametrize(
    ("expressions", "text"),
    [
        (
            [{"match": {"op": "in", "left": {"ct": {"key": "state"}}, "right": "invalid"}}],
            "ct state established accept",
        ),
        (
            [{"limit": {"rate": 5, "burst": 20, "per": "second"}}, {"accept": None}],
            "limit rate 5/second accept",
        ),
        (
            [{"limit": {"rate": 5, "burst": 5, "per": "second"}}, {"accept": None}],
            "limit rate 5/second burst 10 packets accept",
        ),
        (
            [
                {
                    "limit": {
                        "rate": 5,
                        "burst": 20,
                        "per": "second",
                        "inv": True,
                    }
                },
                {"accept": None},
            ],
            "limit rate over 5/second accept",
        ),
        (
            [{"log": {"prefix": "other: "}}, {"drop": None}],
            'log prefix "reemote-drop: " drop',
        ),
        (
            [{"log": {"prefix": "x: ", "level": "debug"}}, {"drop": None}],
            'log prefix "x: " drop',
        ),
    ],
)
async def test_a_different_live_shape_still_changes(expressions, text):
    """The round-trip leniency must not swallow a real difference."""
    host = live_host(expressions)
    ctx = make_ctx(host)
    commands = [
        command async for command in nftables.rule(ctx, "input", "filter", text)
    ]
    assert len(commands) == 1 and ctx.changed


async def test_ownership_comment_matches_a_live_membership_rule():
    """The comment and the operator fix have to hold together."""
    host = live_host(
        [
            {"match": {"op": "in", "left": {"ct": {"key": "state"}}, "right": "established"}},
            {"accept": None},
        ],
        comment="reemote:baseline",
    )
    ctx = make_ctx(host)
    assert [
        command
        async for command in nftables.rule(
            ctx,
            "input",
            "filter",
            "ct state established accept",
            comment="reemote:baseline",
        )
    ] == []
    assert not ctx.changed
