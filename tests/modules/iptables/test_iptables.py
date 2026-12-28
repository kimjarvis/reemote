# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Fixtures and remaining unit tests for the iptables module.

The YAML fixture suite under ``tests/fixtures/modules/iptables`` covers all
fourteen facts (``IptablesChains``, ``IptablesRules``, ``IptablesRulesOrdered``,
``IptablesTables``, ``IptablesVersion``, ``IptablesModules``, ``IpSets``,
``IptablesPersistence`` and their ``Ip6tables`` siblings) and all eight
operations (``chain``, ``rule``, ``policy``, ``flush``, ``zero``, ``save``,
``restore``, ``ipset``), including command shells, quoting, idempotent
no-ops, error messages and wait forwarding.

This module keeps the aspects the fixture harness does not model: the
two-tier transport path (the ``sudo -n`` retry, denied-login elevation,
``CommandNotFoundError`` and ``PrivilegeError``), ``SimulatedHost`` seam
projections with their copy-on-read semantics and dispatch mutators,
``gather_fact`` fan-out, pure parser and helper functions, command descriptors
and privilege wrappers, unknown ``**kwargs`` absorption, wait validation before
fact reads, and end-to-end ``run_prepare`` + ``run_apply`` convergence, dry
runs and two-host lockstep.

``asyncio_mode = "auto"`` lets the async tests below run without decorators.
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
from reemote.modules import iptables
from reemote.modules.iptables.iptables import (
    _ICMP_TYPES,
    _ICMPV6_TYPES,
    _PROTOCOL_MATCH_MODULE,
    Ip6tablesChains,
    Ip6tablesPersistence,
    Ip6tablesRules,
    Ip6tablesRulesOrdered,
    Ip6tablesTables,
    Ip6tablesVersion,
    IpSet,
    IpsetCreateCommand,
    IpsetDestroyCommand,
    IpsetEntryCommand,
    IpSets,
    IptablesChainCommand,
    IptablesChains,
    IptablesFlushCommand,
    IptablesModules,
    IptablesOrderedRule,
    IptablesPersistence,
    IptablesPolicyCommand,
    IptablesRestoreCommand,
    IptablesRule,
    IptablesRuleCommand,
    IptablesRules,
    IptablesRulesOrdered,
    IptablesSaveCommand,
    IptablesTables,
    IptablesVersion,
    IptablesVersionInfo,
    IptablesZeroCommand,
    _canonical_extras,
    _canonical_rule,
    _normalize_icmp_code,
    _normalize_icmp_type,
    _parse_extras,
    _parse_iptables_rule,
    _wait_args,
)
from tests.simulated_host import SimulatedHost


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


def ordered_row(**overrides) -> IptablesOrderedRule:
    """One numbered row with every column defaulted, for seam seeding."""
    row: IptablesOrderedRule = {
        "chain": "INPUT",
        "number": 1,
        "packets": 0,
        "bytes": 0,
        "target": "ACCEPT",
        "protocol": "all",
        "opt": "--",
        "in_interface": "*",
        "out_interface": "*",
        "source": "0.0.0.0/0",
        "destination": "0.0.0.0/0",
        "options": "",
    }
    row.update(overrides)
    return row


def ipset_record(set_type: str = "hash:ip", members: tuple[str, ...] = ()) -> IpSet:
    """One ipset record with realistic metadata, for seam seeding."""
    return {
        "type": set_type,
        "revision": 4,
        "header": "family inet hashsize 1024 maxelem 65536",
        "size_in_memory": 448,
        "references": 0,
        "members": list(members),
    }


# --- IptablesRules / IptablesChains: shared fixture data and transport tiers -------------


# The baseline's ``iptables.IptablesRules`` filter fixture output verbatim.
IPTABLES_SAVE_FILTER = (
    "# Generated by iptables-save v1.6.0 on Thu Sep 15 08:57:45 2016\n"
    "-A PREROUTING -i eth0 -p tcp -j DNAT --to-destination 10.10.10.10:8080\n"
    "-A OUTPUT -o eth1 ! -s 10.10.10.10/32 -j DROP --another argument\n"
    "-A OUTPUT -o eth1 ! -s 10.10.10.10/32 -j DROP --another 'argument with spaces'\n"
    "-A INPUT -p tcp -m comment --comment 'This rule is amazing!' -j ACCEPT\n"
)

# The fixture's ``fact`` value verbatim: four parsed definitions.
IPTABLES_RULES_FACT: list[IptablesRule] = [
    {
        "chain": "PREROUTING",
        "protocol": "tcp",
        "in_interface": "eth0",
        "to_destination": "10.10.10.10:8080",
        "jump": "DNAT",
    },
    {
        "chain": "OUTPUT",
        "out_interface": "eth1",
        "not_source": "10.10.10.10/32",
        "jump": "DROP",
        "extras": [["--another", "argument"]],
    },
    {
        "chain": "OUTPUT",
        "out_interface": "eth1",
        "not_source": "10.10.10.10/32",
        "jump": "DROP",
        "extras": [["--another", "argument with spaces"]],
    },
    {
        "chain": "INPUT",
        "protocol": "tcp",
        "jump": "ACCEPT",
        "extras": [
            ["--comment", "This rule is amazing!"],
            ["-m", "comment"],
        ],
    },
]

# The baseline's ``iptables.IptablesChains`` fixture output verbatim (mangle).
MANGLE_SAVE_OUTPUT = (
    "# Generated by iptables-save v1.6.0 on Thu Sep 15 08:57:45 2016\n"
    "*mangle\n"
    ":PREROUTING ACCEPT [254:32482]\n"
    ":INPUT ACCEPT [254:32482]\n"
    ":FORWARD DROP [0:0]\n"
    ":OUTPUT ACCEPT [212:42928]\n"
)

CHAINS_FACT = {
    "PREROUTING": "ACCEPT",
    "INPUT": "ACCEPT",
    "FORWARD": "DROP",
    "OUTPUT": "ACCEPT",
}

# The privileged-read shells the save facts issue (the probe: the bare
# read plus the passwordless sudo -n retry; a denial re-reads elevated).
SAVE_FILTER_SHELL = (
    "iptables-save -t filter || sudo -n iptables-save -t filter"
)


async def test_denied_save_read_reloads_elevated():
    """The two-tier contract (issue #52): a login the probe denies
    (failed read, failed passwordless ``sudo -n``) re-reads the same
    command elevated, and the elevated answer is what parses."""
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr="sudo: a password is required",
        elevated_stdout=IPTABLES_SAVE_FILTER,
    )
    assert await IptablesRules.process(host) == IPTABLES_RULES_FACT
    assert host.shells[0] == SAVE_FILTER_SHELL
    assert host.shells[-1].startswith("sudo ")
    assert "iptables-save -t filter" in host.shells[-1]


async def test_denied_chains_read_reloads_elevated():
    """The mangle chains fact rides the same two tiers, and the elevated one
    picks its tool with a once-per-host availability probe (issue #78)."""
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr="sudo: a password is required",
        elevated_stdout=MANGLE_SAVE_OUTPUT,
    )
    assert await IptablesChains.process(host, "mangle") == CHAINS_FACT
    assert len(host.shells) == 3
    assert host.shells[1] == "sudo -n true"
    assert host.shells[-1].startswith("sudo ")


async def test_missing_binary_raises_command_not_found():
    """A missing ``iptables-save`` never reads as the empty default
    (issue #52's swallowed-127 fix): the probe's failure text raises
    ``CommandNotFoundError``."""
    host = CannedShellHost(
        "", exit_status=1, stderr="sudo: iptables-save: command not found"
    )
    with pytest.raises(CommandNotFoundError):
        await IptablesRules.process(host)


async def test_elevated_refusal_propagates():
    """Refusal-on-refusal fails loud (the mysql precedent): when the
    elevated re-read is refused too the ``PrivilegeError`` propagates
    instead of silently reading the empty default."""
    host = CannedShellHost("", exit_status=1, stderr="sudo: a password is required")
    with pytest.raises(PrivilegeError):
        await IptablesRules.process(host)


async def test_denied_seam_rules_read_reloads_elevated_offline():
    """The SimulatedHost seam honours ``firewall_reads_denied``: the
    unprivileged tier answers the denial sentinel, the elevated re-read falls
    back to the in-memory state -- the two-tier contract, offline, copied."""
    rule: IptablesRule = {"chain": "INPUT", "jump": "ACCEPT"}
    host = SimulatedHost(name="h", iptables_rules={"filter": [rule]})
    host.firewall_reads_denied = True
    result = await IptablesRules.process(host)
    assert result == [rule]
    result[0]["jump"] = "DROP"
    assert host.iptables_rules["filter"][0]["jump"] == "ACCEPT"


async def test_denied_seam_chains_read_reloads_elevated_offline():
    """The chains seam runs the same denied-then-elevated dance offline."""
    host = SimulatedHost(name="h", iptables_chains={"filter": {"INPUT": "ACCEPT"}})
    host.firewall_reads_denied = True
    assert await IptablesChains.process(host) == {"INPUT": "ACCEPT"}


# --- Parser edge cases ---------------------------------------------------------------


def test_parse_extras_sorts_and_joins_values():
    """The baseline's parse_extras semantics: multi-token values join with
    spaces and the pairs sort, so argument order never breaks equality."""
    assert _parse_extras(["--b", "2", "--a", "1"]) == [["--a", "1"], ["--b", "2"]]
    assert _parse_extras(["--another", "argument", "with", "spaces"]) == [
        ["--another", "argument with spaces"]
    ]
    assert _parse_extras([]) == []


def test_parse_iptables_rule_negations_and_named_keys():
    """The fixture's negated line: ``! -s`` becomes ``not_source`` and the
    unmapped ``--another`` flag lands in extras."""
    assert _parse_iptables_rule(
        "-A OUTPUT -o eth1 ! -s 10.10.10.10/32 -j DROP --another argument"
    ) == {
        "chain": "OUTPUT",
        "out_interface": "eth1",
        "not_source": "10.10.10.10/32",
        "jump": "DROP",
        "extras": [["--another", "argument"]],
    }


def test_rules_parse_preserves_negated_unmapped_matchers():
    """Negation changes rule identity even when the matcher has no named
    definition key, while the negated ctstate value remains orderless."""
    positive, negated = IptablesRules.parse(
        [
            "-A INPUT -p tcp -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
            "-A INPUT -p tcp -m conntrack ! --ctstate RELATED,ESTABLISHED -j ACCEPT",
        ]
    )

    assert positive["extras"] == [
        ["--ctstate", "RELATED,ESTABLISHED"],
        ["-m", "conntrack"],
    ]
    assert negated["extras"] == [
        ["! --ctstate", "RELATED,ESTABLISHED"],
        ["-m", "conntrack"],
    ]
    assert _canonical_rule(positive) != _canonical_rule(negated)
    assert _canonical_rule(negated) == _canonical_rule(
        IptablesRules.parse(
            [
                (
                    "-A INPUT -p tcp -m conntrack ! --ctstate "
                    "ESTABLISHED,RELATED -j ACCEPT"
                )
            ]
        )[0]
    )


# --- SimulatedHost seams: projections and copy-on-read ------------------------------------


async def test_chains_seam_projects_the_table_and_copies():
    """The table-keyed store projects one table; an unseeded table reads
    {} and mutating the result never mutates the state."""
    host = SimulatedHost(name="h", iptables_chains={"filter": {"INPUT": "ACCEPT"}})
    result = await IptablesChains.process(host)
    assert result == {"INPUT": "ACCEPT"}
    result["INPUT"] = "DROP"
    assert host.iptables_chains == {"filter": {"INPUT": "ACCEPT"}}
    assert await IptablesChains.process(host, "nat") == {}


async def test_ip6_chains_seam_is_separate():
    """The IPv6 fact reads only the ip6tables_chains field."""
    host = SimulatedHost(
        name="h",
        iptables_chains={"filter": {"INPUT": "ACCEPT"}},
        ip6tables_chains={"filter": {"INPUT": "DROP"}},
    )
    assert await Ip6tablesChains.process(host) == {"INPUT": "DROP"}


async def test_rules_seam_copies_the_extras_pairs():
    """The copy is deep enough for the nested extras pairs: mutating a
    returned pair never mutates the stored definition."""
    rule: IptablesRule = {
        "chain": "INPUT",
        "jump": "ACCEPT",
        "extras": [["--comment", "keep"]],
    }
    host = SimulatedHost(name="h", iptables_rules={"filter": [rule]})
    result = await IptablesRules.process(host)
    assert result == [rule]
    result[0]["extras"][0][1] = "changed"
    result[0]["jump"] = "DROP"
    assert host.iptables_rules["filter"][0]["extras"] == [["--comment", "keep"]]
    assert host.iptables_rules["filter"][0]["jump"] == "ACCEPT"
    assert await IptablesRules.process(host, "nat") == []


async def test_ip6_rules_seam_is_separate():
    """The IPv6 fact reads only the ip6tables_rules field."""
    host = SimulatedHost(
        name="h",
        ip6tables_rules={"filter": [{"chain": "INPUT", "jump": "DROP"}]},
    )
    assert await Ip6tablesRules.process(host) == [{"chain": "INPUT", "jump": "DROP"}]
    assert await IptablesRules.process(host) == []


async def test_ordered_seam_filters_by_chain_and_copies():
    """The chain argument filters the flat row list; each returned row
    is a copy."""
    host = SimulatedHost(
        name="h",
        iptables_ordered_rules={
            "filter": [
                ordered_row(number=1, packets=1420),
                ordered_row(chain="OUTPUT", number=1),
            ]
        },
    )
    result = await IptablesRulesOrdered.process(host, "filter", "INPUT")
    assert result == [ordered_row(number=1, packets=1420)]
    result[0]["packets"] = 0
    assert host.iptables_ordered_rules["filter"][0]["packets"] == 1420
    assert len(await IptablesRulesOrdered.process(host)) == 2


async def test_ip6_ordered_seam_is_separate():
    """The IPv6 fact reads only the ip6tables_ordered_rules field."""
    host = SimulatedHost(
        name="h",
        ip6tables_ordered_rules={"filter": [ordered_row(source="::/0", destination="::/0")]},
    )
    rows = await Ip6tablesRulesOrdered.process(host)
    assert rows[0]["source"] == "::/0"
    assert await IptablesRulesOrdered.process(host) == []


async def test_tables_seams_copy_on_read():
    """Both table-name lists are copied, never handed out by reference."""
    host = SimulatedHost(
        name="h", iptables_tables=["filter", "nat"], ip6tables_tables=["filter"]
    )
    result = await IptablesTables.process(host)
    result.append("mangle")
    assert host.iptables_tables == ["filter", "nat"]
    assert await Ip6tablesTables.process(host) == ["filter"]
    assert await IptablesTables.process(SimulatedHost(name="h")) == []


async def test_version_seam_empty_dict_reads_none():
    """The empty-dict default projects to None (an unseeded host); a
    seeded record is returned as a copy."""
    assert await IptablesVersion.process(SimulatedHost(name="h")) is None
    record: IptablesVersionInfo = {"version": "1.8.9", "backend": "nf_tables"}
    host = SimulatedHost(name="h", iptables_version=dict(record))
    result = await IptablesVersion.process(host)
    assert result == record
    assert result is not None
    result["backend"] = "legacy"
    assert host.iptables_version == record


async def test_ip6_version_seam_is_separate():
    """The IPv6 fact reads only the ip6tables_version field."""
    host = SimulatedHost(
        name="h", ip6tables_version={"version": "1.8.9", "backend": "legacy"}
    )
    assert await Ip6tablesVersion.process(host) == {
        "version": "1.8.9",
        "backend": "legacy",
    }
    assert await IptablesVersion.process(host) is None


async def test_modules_seam_copies_on_read():
    """The module-name list is copied on read."""
    host = SimulatedHost(name="h", iptables_modules=["xt_conntrack"])
    result = await IptablesModules.process(host)
    result.append("xt_set")
    assert host.iptables_modules == ["xt_conntrack"]


async def test_ipsets_seam_copies_the_member_lists():
    """Each record is copied including its member list."""
    host = SimulatedHost(
        name="h", ipsets={"blacklist": ipset_record(members=("10.0.0.5",))}
    )
    result = await IpSets.process(host)
    assert result["blacklist"]["members"] == ["10.0.0.5"]
    result["blacklist"]["members"].append("10.0.0.6")
    assert host.ipsets["blacklist"]["members"] == ["10.0.0.5"]


async def test_persistence_seam_defaults_to_drifted():
    """An unseeded path reads False (an absent snapshot file); a seeded
    path answers its flag, per family."""
    host = SimulatedHost(
        name="h",
        iptables_persistence={"/etc/iptables/rules.v4": True},
        ip6tables_persistence={"/etc/iptables/rules.v6": True},
    )
    assert await IptablesPersistence.process(host) is True
    assert await IptablesPersistence.process(host, "/tmp/other.v4") is False
    assert await Ip6tablesPersistence.process(host) is True
    assert await IptablesPersistence.process(SimulatedHost(name="h")) is False


# --- gather_fact fan-outs -------------------------------------------------------------------


async def test_gather_fact_chains_fans_out_the_table():
    """The table argument fans out to every host's seam read, keyed by
    host name."""
    host1 = SimulatedHost(name="web1", iptables_chains={"nat": {"PREROUTING": "ACCEPT"}})
    host2 = SimulatedHost(name="web2")
    chains = await gather_fact([host1, host2], IptablesChains, "nat")
    assert chains == {"web1": {"PREROUTING": "ACCEPT"}, "web2": {}}


async def test_gather_fact_tables_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    proc-file shell."""
    host1 = CannedShellHost("filter\nnat\n")
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    tables = await gather_fact([host1, host2], IptablesTables)
    assert tables == {"web1": ["filter", "nat"], "web2": []}
    assert host1.last_shell == IptablesTables.COMMAND
    assert host2.last_shell == IptablesTables.COMMAND


# --- xtables lock wait -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("wait", "expected"),
    [(False, ()), (True, ("-w",)), (0, ("-w", "0")), (5, ("-w", "5"))],
)
def test_wait_args_render_native_xtables_options(wait, expected):
    """False preserves fail-fast behavior, True waits forever, and an
    integer renders the native bounded wait."""
    assert _wait_args(wait) == expected


@pytest.mark.parametrize("wait", [-1, 1.5, "5", None])
def test_wait_args_reject_invalid_values(wait):
    """Only booleans and non-negative integers are valid wait values."""
    with pytest.raises(ValueError) as excinfo:
        _wait_args(wait)
    assert str(excinfo.value) == (
        f"wait must be a boolean or a non-negative integer (got {wait!r})"
    )


@pytest.mark.parametrize("wait", [True, 5])
def test_wait_commands_render_native_xtables_options(wait):
    """Every mutation descriptor renders -w in the native command, with
    restore keeping it inside the elevated sh wrapper."""
    suffix = " -w" if wait is True else f" -w {wait}"
    cases = [
        (
            IptablesChainCommand(chain="MYCHAIN", present=False, wait=wait),
            "iptables -t filter -X MYCHAIN" + suffix,
        ),
        (
            IptablesPolicyCommand(chain="INPUT", policy="DROP", wait=wait),
            "iptables -t filter -P INPUT DROP" + suffix,
        ),
        (
            IptablesRuleCommand(
                action="-I",
                chain="INPUT",
                spec=("-j", "ACCEPT"),
                position=2,
                wait=wait,
            ),
            "iptables -t filter -I INPUT 2" + suffix + " -j ACCEPT",
        ),
        (
            IptablesFlushCommand(chain="INPUT", version=6, wait=wait),
            "ip6tables -t filter -F INPUT" + suffix,
        ),
        (
            IptablesZeroCommand(table="nat", wait=wait),
            "iptables -t nat -Z" + suffix,
        ),
        (
            IptablesRestoreCommand(
                path="/tmp/rules.v6", version=6, noflush=True, wait=wait
            ),
            "sh -c 'ip6tables-restore" + suffix + " -n < /tmp/rules.v6'",
        ),
    ]
    for command, expected in cases:
        assert command.shell() == expected


async def test_rule_wait_is_forwarded_without_affecting_idempotence():
    """Wait changes command execution only, not rule comparison state."""
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        c
        async for c in iptables.rule(
            ctx, "INPUT", "ACCEPT", append=False, position=1, version=6, wait=5
        )
    ]
    await send_command(host, commands[0])
    ctx2 = make_ctx(host)
    again = [
        c
        async for c in iptables.rule(
            ctx2, "INPUT", "ACCEPT", append=False, position=1, version=6, wait=5
        )
    ]
    assert not ctx2.changed
    assert again == []


@pytest.mark.parametrize(
    ("operation", "args"),
    [
        (iptables.chain, ("INPUT",)),
        (iptables.policy, ("INPUT", "DROP")),
        (iptables.rule, ("INPUT", "ACCEPT")),
        (iptables.flush, ()),
        (iptables.zero, ()),
        (iptables.restore, ("/tmp/rules.v4",)),
    ],
)
async def test_invalid_wait_fails_before_reading_facts(operation, args):
    """Every wait-aware operation validates before its first transport read."""
    host = CannedShellHost("")
    ctx = make_ctx(host)
    with pytest.raises(ValueError):
        [c async for c in operation(ctx, *args, wait=-1)]
    assert host.shells == []


# --- Command descriptors ---------------------------------------------------------------------


def test_chain_command_renders_create_and_delete():
    """The present flag toggles -N/-X; table, chain and version render,
    metacharacters quoted."""
    assert IptablesChainCommand(chain="MYCHAIN").shell() == "iptables -t filter -N MYCHAIN"
    assert IptablesChainCommand(chain="MYCHAIN", present=False).shell() == (
        "iptables -t filter -X MYCHAIN"
    )
    assert IptablesChainCommand(chain="MYCHAIN", table="mangle", version=6).shell() == (
        "ip6tables -t mangle -N MYCHAIN"
    )
    assert IptablesChainCommand(chain="MY;CHAIN", table="na;t").shell() == (
        "iptables -t 'na;t' -N 'MY;CHAIN'"
    )


def test_policy_command_renders_and_elevates():
    """The -P form; sudo prefixes the whole shell, su wraps it."""
    cmd = IptablesPolicyCommand(chain="INPUT", policy="DROP")
    assert cmd.shell() == "iptables -t filter -P INPUT DROP"
    assert command_shell(cmd) == "iptables -t filter -P INPUT DROP"
    assert command_shell(cmd, sudo=True) == "sudo iptables -t filter -P INPUT DROP"
    assert command_shell(cmd, su=True) == (
        f"su -c {shlex.quote('iptables -t filter -P INPUT DROP')}"
    )


def test_rule_command_renders_the_three_verbs():
    """-A appends, -I inserts (with the optional 1-based position), -D
    deletes; a position on -A/-D never renders."""
    spec = ("-p", "tcp", "-j", "DROP")
    assert IptablesRuleCommand(action="-A", chain="INPUT", spec=spec).shell() == (
        "iptables -t filter -A INPUT -p tcp -j DROP"
    )
    assert IptablesRuleCommand(action="-I", chain="INPUT", spec=spec, position=3).shell() == (
        "iptables -t filter -I INPUT 3 -p tcp -j DROP"
    )
    assert IptablesRuleCommand(action="-I", chain="INPUT", spec=spec).shell() == (
        "iptables -t filter -I INPUT -p tcp -j DROP"
    )
    assert IptablesRuleCommand(action="-D", chain="INPUT", spec=spec).shell() == (
        "iptables -t filter -D INPUT -p tcp -j DROP"
    )
    assert IptablesRuleCommand(
        action="-A", chain="INPUT", spec=spec, position=3
    ).shell() == "iptables -t filter -A INPUT -p tcp -j DROP"


def test_flush_and_zero_commands_render_the_scope():
    """A chain scopes the -F/-Z; None omits the argument (whole table)."""
    assert IptablesFlushCommand().shell() == "iptables -t filter -F"
    assert IptablesFlushCommand(chain="INPUT").shell() == "iptables -t filter -F INPUT"
    assert IptablesFlushCommand(table="nat", version=6).shell() == "ip6tables -t nat -F"
    assert IptablesZeroCommand().shell() == "iptables -t filter -Z"
    assert IptablesZeroCommand(chain="INPUT", version=6).shell() == (
        "ip6tables -t filter -Z INPUT"
    )


def test_save_command_wraps_the_redirect():
    """The ``>`` redirect lives inside sh -c so sudo covers the write;
    the path is quoted inside the wrapper."""
    cmd = IptablesSaveCommand(path="/etc/iptables/rules.v4")
    assert cmd.shell() == "sh -c 'iptables-save > /etc/iptables/rules.v4'"
    assert command_shell(cmd, sudo=True) == (
        "sudo sh -c 'iptables-save > /etc/iptables/rules.v4'"
    )
    assert IptablesSaveCommand(path="/tmp/my rules.v6", version=6).shell() == (
        "sh -c 'ip6tables-save > '\"'\"'/tmp/my rules.v6'\"'\"''"
    )


def test_restore_command_wraps_the_redirect():
    """The ``<`` redirect lives inside sh -c; noflush adds -n."""
    assert IptablesRestoreCommand(path="/tmp/rules.v4").shell() == (
        "sh -c 'iptables-restore < /tmp/rules.v4'"
    )
    assert IptablesRestoreCommand(path="/tmp/rules.v6", version=6, noflush=True).shell() == (
        "sh -c 'ip6tables-restore -n < /tmp/rules.v6'"
    )
    assert command_shell(
        IptablesRestoreCommand(path="/tmp/rules.v4"), sudo=True
    ) == "sudo sh -c 'iptables-restore < /tmp/rules.v4'"


def test_ipset_commands_render_create_destroy_and_membership():
    """Creates and adds ride -exist; deletes carry no tolerance flag;
    names and entries are quoted."""
    assert IpsetCreateCommand(set_name="blacklist").shell() == (
        "ipset create blacklist hash:ip -exist"
    )
    assert IpsetCreateCommand(set_name="blacklist", set_type="hash:net").shell() == (
        "ipset create blacklist hash:net -exist"
    )
    assert IpsetDestroyCommand(set_name="blacklist").shell() == "ipset destroy blacklist"
    assert IpsetEntryCommand(set_name="blacklist", entry="10.0.0.5").shell() == (
        "ipset add blacklist 10.0.0.5 -exist"
    )
    assert IpsetEntryCommand(
        set_name="blacklist", entry="10.0.0.5", present=False
    ).shell() == "ipset del blacklist 10.0.0.5"
    assert IpsetEntryCommand(set_name="black;list", entry="1.2.3.4;id").shell() == (
        "ipset add 'black;list' '1.2.3.4;id' -exist"
    )


# --- iptables.chain --------------------------------------------------------------------------------


async def test_chain_absorbs_unknown_kwargs():
    """Unknown keyword arguments (the baseline's globals) are absorbed."""
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        c async for c in iptables.chain(ctx, "MYCHAIN", some_global="ignored")
    ]
    assert ctx.changed
    assert commands == [IptablesChainCommand(chain="MYCHAIN")]


# --- iptables.rule: typed-matcher seam round trips ------------------------------------------


async def test_rule_typed_matchers_round_trip_through_the_seam():
    """The typed-matcher decision end to end: the yielded spec applies
    through the seam, and the stored definition (implicit ``-m tcp``
    included) compares equal to the operation's comparison form, so the
    second materialize is a no-op."""
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        c
        async for c in iptables.rule(
            ctx, "INPUT", "ACCEPT",
            protocol="tcp", destination_port=22,
            ctstate=("NEW",), comment="allow-ssh",
        )
    ]
    assert ctx.changed
    await send_command(host, commands[0])
    assert host.iptables_rules["filter"] == [
        {
            "chain": "INPUT",
            "protocol": "tcp",
            "jump": "ACCEPT",
            "extras": [
                ["--comment", "allow-ssh"],
                ["--ctstate", "NEW"],
                ["--dport", "22"],
                ["-m", "comment"],
                ["-m", "conntrack"],
                ["-m", "tcp"],
            ],
        }
    ]
    ctx2 = make_ctx(host)
    again = [
        c
        async for c in iptables.rule(
            ctx2, "INPUT", "ACCEPT",
            protocol="tcp", destination_port=22,
            ctstate=("NEW",), comment="allow-ssh",
        )
    ]
    assert not ctx2.changed
    assert ctx2.reason == "iptables INPUT rule exists"
    assert again == []


async def test_rule_ctstate_real_iptables_save_round_trip():
    """A real save-output shape flows through the transport fact parser into
    the operation: the cached fact reports the host's own state order and
    the read shell is issued only once."""
    host = CannedShellHost(
        "# Generated by iptables-save v1.8.10 on Tue Dec  1 00:00:00 2026\n"
        "*filter\n"
        ":INPUT ACCEPT [0:0]\n"
        ":FORWARD ACCEPT [0:0]\n"
        ":OUTPUT ACCEPT [0:0]\n"
        "-A INPUT -p tcp -m tcp --dport 22 -m conntrack "
        "--ctstate RELATED,ESTABLISHED -m comment "
        "--comment allow-established-ssh -j ACCEPT\n"
        "COMMIT\n"
        "# Completed on Tue Dec  1 00:00:00 2026\n"
    )
    ctx = make_ctx(host)
    async for _ in iptables.rule(
        ctx, "INPUT", "ACCEPT",
        protocol="tcp", destination_port=22,
        ctstate=("ESTABLISHED", "RELATED"), comment="allow-established-ssh",
    ):
        pass
    rules = await ctx.facts.get(IptablesRules, "filter")
    assert host.shells == [SAVE_FILTER_SHELL]
    ctstate = next(
        value for flag, value in rules[0]["extras"] if flag == "--ctstate"
    )
    assert ctstate == "RELATED,ESTABLISHED"


def test_canonical_extras_sorts_only_the_set_valued_flags():
    """The pure helper: a set-valued flag's parts are sorted, an ordered
    value like ``--dports`` is untouched, and the input is not mutated."""
    extras = [["--dports", "443,80"], ["--ctstate", "RELATED,ESTABLISHED,INVALID"]]
    assert _canonical_extras(extras) == [
        ["--ctstate", "ESTABLISHED,INVALID,RELATED"],
        ["--dports", "443,80"],
    ]
    assert extras == [["--dports", "443,80"], ["--ctstate", "RELATED,ESTABLISHED,INVALID"]]
    rule: IptablesRule = {"chain": "INPUT", "jump": "ACCEPT"}
    assert _canonical_rule(rule) == rule
    assert _canonical_rule({"chain": "INPUT", "jump": "ACCEPT", "extras": extras})[
        "extras"
    ] == [["--ctstate", "ESTABLISHED,INVALID,RELATED"], ["--dports", "443,80"]]


async def test_rule_match_set_renders_the_ipset_match():
    """The ``(set_name, direction)`` pair renders ``-m set --match-set``;
    the comparison folds it into extras like every typed matcher."""
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        c
        async for c in iptables.rule(
            ctx, "INPUT", "DROP", match_set=("blacklist", "src")
        )
    ]
    await send_command(host, commands[0])
    ctx2 = make_ctx(host)
    again = [
        c
        async for c in iptables.rule(
            ctx2, "INPUT", "DROP", match_set=("blacklist", "src")
        )
    ]
    assert not ctx2.changed
    assert again == []


# --- iptables.rule: ICMP/ICMPv6 matchers and the protocol match-module map (issue #49)


def test_normalize_icmp_type_symbolic_and_numeric():
    """The normalizer maps a symbolic name to the numeric form iptables-save
    prints, passes an int/numeric string through, and rejects an unknown
    name or an out-of-range number."""
    assert _normalize_icmp_type("echo-request", _ICMP_TYPES, "ICMP") == "8"
    assert _normalize_icmp_type("ECHO-REQUEST", _ICMP_TYPES, "ICMP") == "8"
    assert _normalize_icmp_type(8, _ICMP_TYPES, "ICMP") == "8"
    assert _normalize_icmp_type("8", _ICMP_TYPES, "ICMP") == "8"
    assert _normalize_icmp_type("router-solicitation", _ICMPV6_TYPES, "ICMPv6") == "133"
    assert _normalize_icmp_type("neighbour-advertisement", _ICMPV6_TYPES, "ICMPv6") == "136"
    with pytest.raises(ValueError) as excinfo:
        _normalize_icmp_type("no-such-type", _ICMP_TYPES, "ICMP")
    assert str(excinfo.value) == (
        "unknown ICMP type 'no-such-type' (not a number or a known name)"
    )
    with pytest.raises(ValueError) as excinfo:
        _normalize_icmp_type(256, _ICMP_TYPES, "ICMP")
    assert str(excinfo.value) == "ICMP type must be 0-255 (got 256)"
    assert _normalize_icmp_code(0, "ICMPv6") == "0"
    with pytest.raises(ValueError) as excinfo:
        _normalize_icmp_code("bad", "ICMPv6")
    assert str(excinfo.value) == "ICMPv6 code must be a number 0-255 (got 'bad')"


def test_protocol_match_module_map():
    """The map answers the auto-loaded extension per protocol: tcp/udp/icmp
    keep their name, ipv6-icmp loads icmp6, and the module-less protocols
    (all, numeric) are absent so no ``-m`` pair is recorded."""
    assert _PROTOCOL_MATCH_MODULE["tcp"] == "tcp"
    assert _PROTOCOL_MATCH_MODULE["udp"] == "udp"
    assert _PROTOCOL_MATCH_MODULE["icmp"] == "icmp"
    assert _PROTOCOL_MATCH_MODULE["ipv6-icmp"] == "icmp6"
    assert "all" not in _PROTOCOL_MATCH_MODULE
    assert "47" not in _PROTOCOL_MATCH_MODULE


async def test_rule_icmp_echo_request_normalizes_and_round_trips():
    """Acceptance criterion 1: a symbolic ``icmp_type='echo-request'`` plans
    one add rendering the numeric ``--icmp-type 8``, applies through the
    seam to the ``-m icmp`` definition iptables-save prints, and no-ops on
    the second pass."""
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        c
        async for c in iptables.rule(
            ctx, "INPUT", "ACCEPT", protocol="icmp", icmp_type="echo-request"
        )
    ]
    assert ctx.changed
    await send_command(host, commands[0])
    assert host.iptables_rules["filter"] == [
        {
            "chain": "INPUT",
            "protocol": "icmp",
            "jump": "ACCEPT",
            "extras": [["--icmp-type", "8"], ["-m", "icmp"]],
        }
    ]
    ctx2 = make_ctx(host)
    again = [
        c
        async for c in iptables.rule(
            ctx2, "INPUT", "ACCEPT", protocol="icmp", icmp_type="echo-request"
        )
    ]
    assert not ctx2.changed
    assert ctx2.reason == "iptables INPUT rule exists"
    assert again == []


async def test_rule_icmpv6_type_round_trips_against_the_icmp6_module():
    """Acceptance criterion 2: ``-p ipv6-icmp`` records ``-m icmp6`` (not the
    protocol name), so an ``icmpv6_type=128`` request converges against the
    ip6tables-save line instead of re-appending every deploy."""
    host = SimulatedHost(name="h")
    ctx = make_ctx(host)
    commands = [
        c
        async for c in iptables.rule(
            ctx, "INPUT", "ACCEPT",
            version=6, protocol="ipv6-icmp", icmpv6_type=128,
        )
    ]
    assert ctx.changed
    await send_command(host, commands[0])
    assert host.ip6tables_rules["filter"] == [
        {
            "chain": "INPUT",
            "protocol": "ipv6-icmp",
            "jump": "ACCEPT",
            "extras": [["--icmpv6-type", "128"], ["-m", "icmp6"]],
        }
    ]
    ctx2 = make_ctx(host)
    again = [
        c
        async for c in iptables.rule(
            ctx2, "INPUT", "ACCEPT",
            version=6, protocol="ipv6-icmp", icmpv6_type=128,
        )
    ]
    assert not ctx2.changed
    assert again == []


# --- SimulatedHost seam dispatch -------------------------------------------------------------


async def test_chain_seam_create_and_delete_cascade():
    """A created chain carries policy "-"; deleting it drops its rules
    and rebuilds the numbered rows, and both drift the persistence."""
    host = SimulatedHost(
        name="h",
        iptables_rules={
            "filter": [
                {"chain": "LOG_DROP", "jump": "LOG"},
                {"chain": "INPUT", "jump": "ACCEPT"},
            ]
        },
        iptables_chains={"filter": {"LOG_DROP": "-", "INPUT": "ACCEPT"}},
        iptables_persistence={"/etc/iptables/rules.v4": True},
    )
    await send_command(host, IptablesChainCommand(chain="NEWCHAIN"))
    assert host.iptables_chains["filter"]["NEWCHAIN"] == "-"
    assert host.iptables_persistence == {"/etc/iptables/rules.v4": False}
    await send_command(host, IptablesChainCommand(chain="LOG_DROP", present=False))
    assert "LOG_DROP" not in host.iptables_chains["filter"]
    assert host.iptables_rules["filter"] == [{"chain": "INPUT", "jump": "ACCEPT"}]
    assert host.iptables_ordered_rules["filter"] == [
        ordered_row(number=1, target="ACCEPT")
    ]


async def test_policy_seam_sets_the_policy():
    """The -P arm records the policy word and drifts the snapshots."""
    host = SimulatedHost(
        name="h",
        iptables_chains={"filter": {"INPUT": "ACCEPT"}},
        iptables_persistence={"/etc/iptables/rules.v4": True},
    )
    await send_command(host, IptablesPolicyCommand(chain="INPUT", policy="DROP"))
    assert host.iptables_chains["filter"]["INPUT"] == "DROP"
    assert host.iptables_persistence == {"/etc/iptables/rules.v4": False}


async def test_rule_seam_append_normalizes_like_iptables_save():
    """The stored definition mirrors the save output: a bare source
    gains /32 and the protocol implies its ``-m`` extras pair."""
    host = SimulatedHost(name="h")
    await send_command(
        host,
        IptablesRuleCommand(
            action="-A",
            chain="INPUT",
            spec=("-p", "tcp", "-s", "10.0.0.5", "--dport 22", "-j", "ACCEPT"),
        ),
    )
    assert host.iptables_rules["filter"] == [
        {
            "chain": "INPUT",
            "protocol": "tcp",
            "source": "10.0.0.5/32",
            "jump": "ACCEPT",
            "extras": [["--dport", "22"], ["-m", "tcp"]],
        }
    ]
    assert host.iptables_ordered_rules["filter"] == [
        ordered_row(
            target="ACCEPT", protocol="tcp", source="10.0.0.5/32"
        )
    ]


async def test_rule_seam_insert_position_and_clamp():
    """An insert addresses the 1-based position within its chain; a
    position past the end appends (tolerant where the real command
    errors), and the rows renumber per chain."""
    host = SimulatedHost(
        name="h",
        iptables_rules={
            "filter": [
                {"chain": "INPUT", "jump": "ACCEPT"},
                {"chain": "INPUT", "jump": "LOG"},
            ]
        },
    )
    await send_command(
        host,
        IptablesRuleCommand(action="-I", chain="INPUT", spec=("-j", "DROP"), position=1),
    )
    assert [r["jump"] for r in host.iptables_rules["filter"]] == ["DROP", "ACCEPT", "LOG"]
    await send_command(
        host,
        IptablesRuleCommand(action="-I", chain="INPUT", spec=("-j", "RETURN"), position=9),
    )
    assert [r["jump"] for r in host.iptables_rules["filter"]] == [
        "DROP", "ACCEPT", "LOG", "RETURN"
    ]
    assert [r["number"] for r in host.iptables_ordered_rules["filter"]] == [1, 2, 3, 4]


async def test_rule_seam_delete_removes_the_first_equal_definition():
    """-D drops the first matching definition and tolerates an absent
    one; the numbered rows rebuild."""
    host = SimulatedHost(
        name="h",
        iptables_rules={
            "filter": [
                {"chain": "INPUT", "jump": "DROP"},
                {"chain": "INPUT", "jump": "DROP"},
            ]
        },
    )
    cmd = IptablesRuleCommand(action="-D", chain="INPUT", spec=("-j", "DROP"))
    await send_command(host, cmd)
    assert host.iptables_rules["filter"] == [{"chain": "INPUT", "jump": "DROP"}]
    await send_command(host, cmd)
    assert host.iptables_rules["filter"] == []
    await send_command(host, cmd)
    assert host.iptables_rules["filter"] == []


async def test_flush_seam_keeps_chains_and_policies():
    """-F drops rules only; chain entries and policies survive, and a
    chain scope flushes only its rules."""
    host = SimulatedHost(
        name="h",
        iptables_chains={"filter": {"INPUT": "DROP", "MYCHAIN": "-"}},
        iptables_rules={
            "filter": [
                {"chain": "INPUT", "jump": "ACCEPT"},
                {"chain": "MYCHAIN", "jump": "LOG"},
            ]
        },
    )
    await send_command(host, IptablesFlushCommand(chain="INPUT"))
    assert host.iptables_rules["filter"] == [{"chain": "MYCHAIN", "jump": "LOG"}]
    await send_command(host, IptablesFlushCommand())
    assert host.iptables_rules["filter"] == []
    assert host.iptables_chains == {"filter": {"INPUT": "DROP", "MYCHAIN": "-"}}


async def test_zero_seam_zeroes_counters_without_drifting():
    """-Z zeroes the seeded rows in place; the rule set and the
    persistence flags are untouched (a save without -c omits counters)."""
    host = SimulatedHost(
        name="h",
        iptables_ordered_rules={
            "filter": [
                ordered_row(number=1, packets=1420, bytes=85200),
                ordered_row(chain="OUTPUT", number=1, packets=17, bytes=1020),
            ]
        },
        iptables_persistence={"/etc/iptables/rules.v4": True},
    )
    await send_command(host, IptablesZeroCommand(chain="INPUT"))
    rows = host.iptables_ordered_rules["filter"]
    assert (rows[0]["packets"], rows[0]["bytes"]) == (0, 0)
    assert (rows[1]["packets"], rows[1]["bytes"]) == (17, 1020)
    await send_command(host, IptablesZeroCommand())
    assert all(r["packets"] == 0 and r["bytes"] == 0 for r in rows)
    assert host.iptables_persistence == {"/etc/iptables/rules.v4": True}


async def test_save_seam_syncs_then_a_rule_mutation_drifts():
    """The save arm sets the path's flag; any later rule change flips
    every stored path back to drifted."""
    host = SimulatedHost(name="h")
    await send_command(host, IptablesSaveCommand(path="/etc/iptables/rules.v4"))
    assert host.iptables_persistence == {"/etc/iptables/rules.v4": True}
    await send_command(
        host, IptablesRuleCommand(action="-A", chain="INPUT", spec=("-j", "DROP"))
    )
    assert host.iptables_persistence == {"/etc/iptables/rules.v4": False}


async def test_restore_seam_loads_an_uploaded_snapshot():
    """The content-aware restore: an iptables-save format file in
    remote_files (the files.put upload) loads its chains and rules,
    replacing the named table, and the path reads synced afterwards."""
    snapshot = (
        "# Generated by reemote\n"
        "*filter\n"
        ":INPUT DROP [0:0]\n"
        ":FORWARD ACCEPT [0:0]\n"
        ":OUTPUT ACCEPT [0:0]\n"
        "-A INPUT -p tcp -m tcp --dport 22 -j ACCEPT\n"
        "COMMIT\n"
    )
    host = SimulatedHost(
        name="h",
        iptables_chains={"filter": {"INPUT": "ACCEPT"}},
        iptables_rules={"filter": [{"chain": "INPUT", "jump": "LOG"}]},
        remote_files={"/tmp/rules.v4": snapshot.encode()},
    )
    await send_command(host, IptablesRestoreCommand(path="/tmp/rules.v4"))
    assert host.iptables_chains["filter"] == {
        "INPUT": "DROP",
        "FORWARD": "ACCEPT",
        "OUTPUT": "ACCEPT",
    }
    assert host.iptables_rules["filter"] == [
        {
            "chain": "INPUT",
            "protocol": "tcp",
            "jump": "ACCEPT",
            "extras": [["--dport", "22"], ["-m", "tcp"]],
        }
    ]
    assert host.iptables_persistence == {"/tmp/rules.v4": True}
    assert host.iptables_ordered_rules["filter"] == [
        ordered_row(target="ACCEPT", protocol="tcp")
    ]


async def test_restore_seam_noflush_merges_and_flag_only_without_content():
    """noflush keeps the existing rules and appends the file's; without
    stored content only the sync flag is set."""
    snapshot = "*filter\n:INPUT DROP [0:0]\n-A INPUT -j ACCEPT\nCOMMIT\n"
    host = SimulatedHost(
        name="h",
        iptables_rules={"filter": [{"chain": "INPUT", "jump": "LOG"}]},
        remote_files={"/tmp/rules.v4": snapshot.encode()},
    )
    await send_command(host, IptablesRestoreCommand(path="/tmp/rules.v4", noflush=True))
    assert [r["jump"] for r in host.iptables_rules["filter"]] == ["LOG", "ACCEPT"]
    host = SimulatedHost(name="h")
    await send_command(host, IptablesRestoreCommand(path="/tmp/absent.v4"))
    assert host.iptables_persistence == {"/tmp/absent.v4": True}
    assert host.iptables_rules == {}


async def test_ipset_seam_tolerance():
    """Creates are -exist tolerant (an existing set keeps its type and
    members), adds dedupe, deletes and destroys tolerate absence."""
    host = SimulatedHost(name="h")
    await send_command(host, IpsetCreateCommand(set_name="blacklist"))
    assert host.ipsets["blacklist"]["type"] == "hash:ip"
    assert host.ipsets["blacklist"]["members"] == []
    await send_command(host, IpsetCreateCommand(set_name="blacklist", set_type="hash:net"))
    assert host.ipsets["blacklist"]["type"] == "hash:ip"
    entry = IpsetEntryCommand(set_name="blacklist", entry="10.0.0.5")
    await send_command(host, entry)
    await send_command(host, entry)
    assert host.ipsets["blacklist"]["members"] == ["10.0.0.5"]
    await send_command(
        host, IpsetEntryCommand(set_name="blacklist", entry="10.0.0.5", present=False)
    )
    assert host.ipsets["blacklist"]["members"] == []
    await send_command(host, IpsetDestroyCommand(set_name="blacklist"))
    await send_command(host, IpsetDestroyCommand(set_name="blacklist"))
    assert host.ipsets == {}


# --- End to end: run_prepare + run_apply --------------------------------------------------------


async def test_rule_end_to_end_add_then_noop():
    """Through the driver: the rule executes under sudo and renders in
    the log; a second prepare sees the stored definition and plans no
    change."""

    def ssh_deploy(host):
        yield op(
            iptables.rule,
            name="Allow SSH",
            chain="INPUT",
            jump="ACCEPT",
            protocol="tcp",
            destination_port=22,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], ssh_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert "$ sudo iptables -t filter -A INPUT -p tcp --dport 22 -j ACCEPT" in format_log(
        report, show_commands=True
    )
    assert host.iptables_rules["filter"][0]["jump"] == "ACCEPT"
    _runtimes, plans2 = await run_prepare([host], ssh_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "iptables INPUT rule exists"


async def test_rule_end_to_end_wait_true_add_then_noop():
    """The elevated -w form reaches the apply log and converges on the
    second prepare without making wait part of the compared rule state."""

    def ssh_deploy(host):
        yield op(
            iptables.rule,
            name="Allow SSH with xtables wait",
            chain="INPUT",
            jump="ACCEPT",
            protocol="tcp",
            destination_port=22,
            wait=True,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], ssh_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        IptablesRuleCommand(
            action="-A",
            chain="INPUT",
            spec=("-p", "tcp", "--dport 22", "-j", "ACCEPT"),
            wait=True,
        ),
    )
    assert (
        "$ sudo iptables -t filter -A INPUT -w -p tcp --dport 22 -j ACCEPT"
        in format_log(report, show_commands=True)
    )
    assert host.iptables_rules["filter"][0]["jump"] == "ACCEPT"
    _runtimes, plans2 = await run_prepare([host], ssh_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "iptables INPUT rule exists"


async def test_firewall_composition_end_to_end():
    """The documented composition: create the LOG_DROP chain, add the
    rate-limited LOG rule into it, save the snapshot. The lockstep apply
    runs them in order; a second prepare no-ops all three (the save sees
    the synced flag its own apply set)."""

    def firewall_deploy(host):
        yield op(
            iptables.chain, name="Create LOG_DROP", chain="LOG_DROP", sudo=True
        )
        yield op(
            iptables.rule,
            name="Log dropped packets",
            chain="LOG_DROP",
            jump="LOG",
            log_prefix="dropped: ",
            limit="10/min",
            sudo=True,
        )
        yield op(iptables.save, name="Persist the rules", sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], firewall_deploy)
    assert [p.changed for p in plans["h"]] == [True, True, True]
    report = await run_apply(runtimes, plans=plans)
    assert len(report.log) == 3
    log = format_log(report, show_commands=True)
    assert "$ sudo iptables -t filter -N LOG_DROP" in log
    assert (
        "$ sudo iptables -t filter -A LOG_DROP -m limit --limit 10/min "
        "-j LOG --log-prefix 'dropped: '" in log
    )
    assert "$ sudo sh -c 'iptables-save > /etc/iptables/rules.v4'" in log
    assert host.iptables_chains["filter"]["LOG_DROP"] == "-"
    assert host.iptables_persistence == {"/etc/iptables/rules.v4": True}
    _runtimes, plans2 = await run_prepare([host], firewall_deploy)
    assert [p.changed for p in plans2["h"]] == [False, False, False]
    assert plans2["h"][2].reason == (
        "iptables rules already match /etc/iptables/rules.v4"
    )


async def test_restore_end_to_end_bulk_recipe():
    """The atomic bulk-apply recipe: a host-side snapshot (uploaded with
    files.put in a real deploy, seeded here) restores through the driver
    and a second prepare reads it synced."""

    def bulk_deploy(host):
        yield op(
            iptables.restore,
            name="Apply the firewall snapshot",
            path="/tmp/rules.v4",
            sudo=True,
        )

    snapshot = (
        "*filter\n"
        ":INPUT DROP [0:0]\n"
        ":FORWARD ACCEPT [0:0]\n"
        ":OUTPUT ACCEPT [0:0]\n"
        "-A INPUT -p tcp -m tcp --dport 22 -j ACCEPT\n"
        "COMMIT\n"
    )
    host = SimulatedHost(
        name="h", remote_files={"/tmp/rules.v4": snapshot.encode()}
    )
    runtimes, plans = await run_prepare([host], bulk_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (IptablesRestoreCommand(path="/tmp/rules.v4"),)
    assert "$ sudo sh -c 'iptables-restore < /tmp/rules.v4'" in format_log(report, show_commands=True)
    assert host.iptables_chains["filter"]["INPUT"] == "DROP"
    assert len(host.iptables_rules["filter"]) == 1
    _runtimes, plans2 = await run_prepare([host], bulk_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "iptables rules already match /tmp/rules.v4"


async def test_restore_end_to_end_wait_true_restore_then_noop():
    """The restore wait stays inside the elevated sh wrapper through the
    driver, and the restored snapshot converges on the second prepare."""

    def bulk_deploy(host):
        yield op(
            iptables.restore,
            name="Apply the firewall snapshot with xtables wait",
            path="/tmp/rules.v4",
            wait=True,
            sudo=True,
        )

    snapshot = (
        "*filter\n"
        ":INPUT DROP [0:0]\n"
        ":FORWARD ACCEPT [0:0]\n"
        ":OUTPUT ACCEPT [0:0]\n"
        "-A INPUT -p tcp -m tcp --dport 22 -j ACCEPT\n"
        "COMMIT\n"
    )
    host = SimulatedHost(
        name="h", remote_files={"/tmp/rules.v4": snapshot.encode()}
    )
    runtimes, plans = await run_prepare([host], bulk_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        IptablesRestoreCommand(path="/tmp/rules.v4", wait=True),
    )
    assert "$ sudo sh -c 'iptables-restore -w < /tmp/rules.v4'" in format_log(report, show_commands=True)
    assert host.iptables_chains["filter"]["INPUT"] == "DROP"
    assert len(host.iptables_rules["filter"]) == 1
    _runtimes, plans2 = await run_prepare([host], bulk_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "iptables rules already match /tmp/rules.v4"


async def test_ipset_end_to_end_create_then_noop():
    """The set and its members land in the seam through the driver; a
    second prepare reads everything present."""

    def blacklist_deploy(host):
        yield op(
            iptables.ipset,
            name="Manage the blacklist",
            set_name="blacklist",
            entries=("10.0.0.5", "192.168.100.5"),
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], blacklist_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert len(entry.commands) == 3
    log = format_log(report, show_commands=True)
    assert "$ sudo ipset create blacklist hash:ip -exist" in log
    assert "$ sudo ipset add blacklist 10.0.0.5 -exist" in log
    assert host.ipsets["blacklist"]["members"] == ["10.0.0.5", "192.168.100.5"]
    _runtimes, plans2 = await run_prepare([host], blacklist_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == (
        "ipset blacklist exists; ipset blacklist entries already present"
    )


async def test_two_host_lockstep_chain_creation():
    """Across two hosts the driver pairs the Nth request: both chains
    create in the same step and each host's log carries its own shell."""

    def chain_deploy(host):
        yield op(iptables.chain, name="Create LOG_DROP", chain="LOG_DROP", sudo=True)

    hosts = [SimulatedHost(name="web1"), SimulatedHost(name="web2")]
    runtimes, plans = await run_prepare(hosts, chain_deploy)
    assert plans["web1"][0].changed
    assert plans["web2"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert len(report.log) == 2
    assert all(entry.changed for entry in report.log)
    for host in hosts:
        assert host.iptables_chains == {"filter": {"LOG_DROP": "-"}}


async def test_rule_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the change is planned (and
    renders in format_plan) but nothing runs, so the rule store stays
    untouched."""

    def ssh_deploy(host):
        yield op(
            iptables.rule,
            name="Allow SSH",
            chain="INPUT",
            jump="ACCEPT",
            protocol="tcp",
            destination_port=22,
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
    assert planned.commands == (
        IptablesRuleCommand(
            action="-A",
            chain="INPUT",
            spec=("-p", "tcp", "--dport 22", "-j", "ACCEPT"),
        ),
    )
    assert "Allow SSH" in format_plan(plans)
    assert host.iptables_rules == {}
