# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Class C tests for nftables JSON facts, descriptors and operations.

Fixture-expressible fact parsing/transport/filtering, op command/reason/no-op
branches, input ``ValueError`` validation, elevation rendering, live ``nft``
JSON rule convergence and ownership-comment matching live in YAML fixtures
under ``tests/fixtures/modules/nftables/`` (5 fact and 6 operation leaves).
This module keeps only what the fixture harness cannot model: fact
``ValueError``/``TypeError``/privilege exception contracts, ``PrivilegeUnavailableError``
fallbacks, ``SimulatedHost`` seam copy/mutator semantics, positive tuple-keyed
dict-fact branches, lazy ``.shell()`` ``ValueError`` errors, structural
descriptor shells, unknown ``**kwargs`` absorption, and real ``bash`` execution
against a fake ``nft`` binary. Existing-table/chain/set positive lookup
branches also stay here because YAML cannot express tuple dict keys.
"""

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
from reemote.hosts import (
    CommandNotFoundError,
    Host,
    PrivilegeError,
)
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


def test_ruleset_rejects_invalid_json_and_non_object():
    with pytest.raises(ValueError):
        NftablesRuleset.parse(["not json"])
    with pytest.raises(TypeError):
        NftablesRuleset.parse(["[]"])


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


@pytest.mark.parametrize(
    ("fact_cls", "kwargs", "expected"),
    [
        (
            NftablesRuleset,
            {},
            {"tables": {}, "chains": {}, "sets": {}, "maps": {}, "rules": []},
        ),
        (NftablesTables, {}, {}),
        (NftablesTables, {"family": "ip"}, {}),
        (NftablesChains, {}, {}),
        (NftablesChains, {"family": "inet", "table": "filter"}, {}),
        (NftablesSets, {}, {}),
        (NftablesSets, {"family": "inet", "table": "filter"}, {}),
        (NftablesRules, {}, []),
        (
            NftablesRules,
            {"family": "inet", "table": "filter", "chain": "input"},
            [],
        ),
    ],
    ids=[
        "ruleset",
        "tables",
        "tables_family_filter",
        "chains",
        "chains_scope_filter",
        "sets",
        "sets_scope_filter",
        "rules",
        "rules_scope_filter",
    ],
)
async def test_privilege_unavailable_falls_back_to_empty_state(
    fact_cls, kwargs, expected
):
    """All 5 facts fall back to their empty shape when elevation has no tool.

    Drives the real ``run_shell_privileged_auto`` tool probe (sudo and doas
    both report ``command not found``) raising ``PrivilegeUnavailableError``.
    Regression for double-unwrapping ``cls.parse([])[cls.CATEGORY]`` (KeyError
    for tables/chains, TypeError for rules): must use ``_empty_ruleset()``
    before category selection.
    """
    host = CannedShellHost("", exit_status=1, stderr="sudo: command not found")
    assert await fact_cls.process(host, **kwargs) == expected
    assert host.shells == [
        NftablesRuleset.COMMAND,
        "sudo -n true",
        "doas -n true",
    ]


async def test_seam_returns_deepcopy_and_elevates_on_reads_denied_flag():
    simulated = seeded_host()
    result = await NftablesSets.process(simulated)
    result[("inet", "filter", "trusted")]["elements"].append("bad")
    assert "bad" not in simulated.nftables_ruleset["sets"][
        ("inet", "filter", "trusted")
    ]["elements"]

    # On a seam host, firewall_reads_denied forces the unprivileged read to
    # report _DENIED and the privileged re-read serves the seam copy.
    simulated.firewall_reads_denied = True
    elevated = await NftablesSets.process(simulated)
    assert elevated[("inet", "filter", "trusted")]["name"] == "trusted"


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (
            NftablesChainCommand(table="filter", name="input", action="policy"),
            "policy command requires a definition",
        ),
        (
            NftablesChainCommand(table="filter", name="input", action="bogus"),
            "unsupported chain action 'bogus'",
        ),
        (
            NftablesChainCommand(
                table="filter", name="input", definition=" {\n  policy accept;\n}"
            ),
            "nftables transaction commands must be single-line strings",
        ),
        (
            NftablesSetCommand(table="filter", name="s", action="bogus"),
            "unsupported set action 'bogus'",
        ),
        (
            NftablesElementsCommand(table="filter", name="s"),
            "elements command requires additions or deletions",
        ),
        (
            NftablesRuleCommand(table="filter", chain="input", action="delete"),
            "deleting a rule requires its handle",
        ),
        (
            NftablesRuleCommand(
                table="filter", chain="input", action="replace", rule="accept"
            ),
            "replacing a rule requires at least one handle",
        ),
        (
            NftablesRuleCommand(table="filter", chain="input", action="bogus"),
            "unsupported rule action 'bogus'",
        ),
        (
            NftablesRulesetCommand(),
            "exactly one of ruleset or src is required",
        ),
        (
            NftablesRulesetCommand(ruleset="table inet {}", src="/tmp/r.nft"),
            "exactly one of ruleset or src is required",
        ),
    ],
)
def test_descriptor_lazy_shell_value_errors(command, message):
    """Raised inside ``.shell()`` during ``parse_commands``, outside op ``try``."""
    with pytest.raises(ValueError, match=message):
        command.shell()


@pytest.mark.parametrize(
    ("args", "kwargs"),
    [
        (("table", "filter"), {"present": False}),
        (("chain", "input", "filter"), {"present": False}),
        (("set", "trusted", "filter"), {"present": False}),
        (("set_elements", "trusted", "filter", []), {}),
        (("rule", "input", "filter", "accept"), {"present": False}),
        (("ruleset",), {"ruleset": "table inet filter {}"}),
    ],
)
async def test_ops_absorb_extra_kwargs(args, kwargs):
    op_name = args[0]
    op_func = getattr(nftables, op_name)
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        command
        async for command in op_func(ctx, *args[1:], future_flag=True, **kwargs)
    ]
    assert ctx.changed == (op_name == "ruleset")
    assert len(commands) == (2 if op_name == "ruleset" else 0)
